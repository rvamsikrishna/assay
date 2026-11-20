from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.chat.conversation import MAX_TOOL_ROUNDS, ChatError, answer, ask
from assay.chat.tools import MAX_READ_LINES, ChatTools
from assay.db.engine import session_scope
from assay.db.models import ChatMessage, Conversation, LlmCall, PullRequest
from assay.git.mirror import Mirror, MirrorError
from assay.github.urls import parse_pr_ref
from assay.jobs import DEFAULT_HANDLERS, claim_next, run_job
from assay.llm.gateway import SystemBlock, ToolTurnRequest, build_tool_params
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from assay.web.views import chat_view
from tests.gitutil import WorkRepo
from tests.harness import Harness, Scenario
from tests.llm_fake import Reply

GH_TOKEN = "ghp_" + "A1b2C3d4E5" * 4


# --- the mirror operations behind the tools --------------------------------------------------


@pytest.fixture
def repo_mirror(tmp_path: Path) -> tuple[Mirror, str, str]:
    work = WorkRepo(tmp_path / "work")
    work.write("src/app.py", "def handler():\n    return 1\n")
    work.write("dir with space/notes.txt", "note: has a colon: here\n")
    base = work.commit()
    work.write("src/app.py", "def handler():\n    return 2  # sort\n")
    work.write(".env", f"TOKEN={GH_TOKEN}\nsort=1\n")
    work.write("img.bin", bytes(range(256)))
    work.write("src/config.py", f'API = "{GH_TOKEN}"  # sort\n')
    head = work.commit()
    mirror = Mirror(tmp_path / "m.git", str(work.path))
    mirror.ensure()
    from assay.git.runner import run_git  # noqa: PLC0415

    run_git(["fetch", "--quiet", str(work.path), "+refs/heads/*:refs/heads/*"], git_dir=mirror.path)
    return mirror, head, base


class TestMirrorSearch:
    def test_grep_fixed_and_regex(self, repo_mirror: tuple[Mirror, str, str]) -> None:
        mirror, head, _ = repo_mirror
        hits, truncated = mirror.grep(head, "has a colon:")
        assert [(h.path, h.line, h.text) for h in hits] == [
            ("dir with space/notes.txt", 1, "note: has a colon: here")
        ]
        assert not truncated
        regex_hits, _ = mirror.grep(head, r"return [0-9]", regex=True)
        assert [(h.path, h.line) for h in regex_hits] == [("src/app.py", 2)]
        assert mirror.grep(head, "nothing matches this")[0] == []

    def test_grep_prefix_and_limit(self, repo_mirror: tuple[Mirror, str, str]) -> None:
        mirror, head, _ = repo_mirror
        hits, _ = mirror.grep(head, "sort", prefix="src")
        assert {h.path for h in hits} == {"src/app.py", "src/config.py"}
        limited, truncated = mirror.grep(head, "sort", limit=1)
        assert len(limited) == 1
        assert truncated

    @pytest.mark.parametrize("prefix", [":(exclude)src", "-x", "../up", "src/*.py", "a[b]"])
    def test_bad_prefixes(self, repo_mirror: tuple[Mirror, str, str], prefix: str) -> None:
        mirror, head, _ = repo_mirror
        with pytest.raises(MirrorError):
            mirror.grep(head, "sort", prefix=prefix)

    def test_bad_patterns(self, repo_mirror: tuple[Mirror, str, str]) -> None:
        mirror, head, _ = repo_mirror
        with pytest.raises(MirrorError, match="invalid search pattern"):
            mirror.grep(head, "(unclosed", regex=True)
        with pytest.raises(MirrorError, match="1 to 500"):
            mirror.grep(head, "")

    def test_list_files(self, repo_mirror: tuple[Mirror, str, str]) -> None:
        mirror, head, _ = repo_mirror
        paths, truncated = mirror.list_files(head)
        assert "dir with space/notes.txt" in paths
        assert not truncated
        assert mirror.list_files(head, "src/")[0] == ["src/app.py", "src/config.py"]
        assert mirror.list_files(head, limit=2)[1]


class TestTools:
    def _tools(self, repo_mirror: tuple[Mirror, str, str]) -> ChatTools:
        mirror, head, base = repo_mirror
        return ChatTools(mirror, head, base)

    def test_read_head_and_base(self, repo_mirror: tuple[Mirror, str, str]) -> None:
        tools = self._tools(repo_mirror)
        head = tools.run(
            "read_file", {"path": "src/app.py", "start_line": 1, "end_line": 50, "version": "head"}
        )
        assert not head.is_error
        assert "     2 |     return 2  # sort" in head.text
        assert head.summary == "read src/app.py:1-2"
        base = tools.run(
            "read_file", {"path": "/src/app.py", "start_line": 2, "end_line": 2, "version": "base"}
        )
        assert "     2 |     return 1" in base.text
        assert base.summary.endswith("(base)")

    def test_read_caps_and_errors(self, repo_mirror: tuple[Mirror, str, str]) -> None:
        tools = self._tools(repo_mirror)
        past = tools.run(
            "read_file", {"path": "src/app.py", "start_line": 9, "end_line": 9, "version": "head"}
        )
        assert past.is_error
        assert "only 2 lines" in past.text
        missing = tools.run(
            "read_file", {"path": "nope.py", "start_line": 1, "end_line": 1, "version": "head"}
        )
        assert missing.is_error
        binary = tools.run(
            "read_file", {"path": "img.bin", "start_line": 1, "end_line": 1, "version": "head"}
        )
        assert binary.text == "img.bin is a binary file."
        bad = tools.run(
            "read_file",
            {"path": "../etc/passwd", "start_line": 1, "end_line": 1, "version": "head"},
        )
        assert bad.is_error
        assert MAX_READ_LINES == 400

    def test_secrets_are_refused_or_masked(self, repo_mirror: tuple[Mirror, str, str]) -> None:
        tools = self._tools(repo_mirror)
        env = tools.run(
            "read_file", {"path": ".env", "start_line": 1, "end_line": 5, "version": "head"}
        )
        assert env.is_error
        assert "never read" in env.text
        config = tools.run(
            "read_file",
            {"path": "src/config.py", "start_line": 1, "end_line": 5, "version": "head"},
        )
        assert GH_TOKEN not in config.text
        assert "[REDACTED GitHub token]" in config.text
        search = tools.run("search_code", {"query": "sort", "regex": False, "path_prefix": ""})
        assert ".env" not in search.text
        assert GH_TOKEN not in search.text
        assert "src/config.py:1:" in search.text

    def test_search_and_list(self, repo_mirror: tuple[Mirror, str, str]) -> None:
        tools = self._tools(repo_mirror)
        none = tools.run("search_code", {"query": "zzz", "regex": False, "path_prefix": ""})
        assert (none.text, none.is_error) == ("No matches.", False)
        bad = tools.run("search_code", {"query": "(", "regex": True, "path_prefix": ""})
        assert bad.is_error
        listed = tools.run("list_files", {"path_prefix": "src"})
        assert listed.text.splitlines() == ["src/app.py", "src/config.py"]
        empty = tools.run("list_files", {"path_prefix": "nowhere"})
        assert empty.text == "No files there."

    def test_unknown_tool_and_bad_input(self, repo_mirror: tuple[Mirror, str, str]) -> None:
        tools = self._tools(repo_mirror)
        assert tools.run("delete_repo", {}).is_error
        assert tools.run("read_file", {}).is_error


# --- the gateway's tool turns -----------------------------------------------------------------


def _turn(messages: list[dict[str, object]], **kwargs: object) -> ToolTurnRequest:
    values: dict[str, object] = {
        "purpose": "chat",
        "model": "claude-sonnet-5-5",
        "system": [SystemBlock("pack", cache=True)],
        "messages": messages,
        "tools": [{"name": "t"}],
        "effort": "medium",
    }
    values.update(kwargs)
    return ToolTurnRequest(**values)  # type: ignore[arg-type]


class TestToolParams:
    def test_masks_user_content_and_keeps_assistant_content(self) -> None:
        assistant: dict[str, object] = {
            "role": "assistant",
            "content": [{"type": "text", "text": f"saw {GH_TOKEN}"}],
        }
        params = build_tool_params(
            _turn(
                [
                    {"role": "user", "content": [{"type": "text", "text": f"why {GH_TOKEN}?"}]},
                    assistant,
                    {
                        "role": "user",
                        "content": [
                            {"type": "tool_result", "tool_use_id": "x", "content": GH_TOKEN}
                        ],
                    },
                    {"role": "user", "content": f"plain {GH_TOKEN}"},
                ]
            )
        )
        sent = params["messages"]
        assert GH_TOKEN not in json.dumps([sent[0], sent[2], sent[3]])
        assert sent[1] is assistant
        assert params["cache_control"] == {"type": "ephemeral"}
        assert params["output_config"] == {"effort": "medium"}
        assert params["fallbacks"] == "default"
        assert "tool_choice" not in params

    def test_final_round_disables_tools(self) -> None:
        params = build_tool_params(
            _turn([], allow_tools=False, effort=None, model="claude-haiku-5-5")
        )
        assert params["tool_choice"] == {"type": "none"}
        assert "output_config" not in params
        assert "fallbacks" not in params


# --- asking and answering, end to end with the fakes ------------------------------------------


def _analysed(h: Harness) -> int:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run_id = queue_analysis(session, h.services, pr).id
        pr_id = pr.id
    run_analysis(h.services, run_id)
    return pr_id


def _ask(h: Harness, pr_id: int, question: str, **kwargs: object) -> int:
    with session_scope(h.sessions) as session:
        conversation = ask(session, h.services, pr_id, question, **kwargs)  # type: ignore[arg-type]
        return conversation.id


def _drain(h: Harness) -> None:
    while (claimed := claim_next(h.services)) is not None:
        run_job(h.services, DEFAULT_HANDLERS, *claimed)


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


class TestConversation:
    def test_question_tool_round_and_answer(self, h: Harness) -> None:
        pr_id = _analysed(h)
        before = len(h.anthropic.requests)
        conversation_id = _ask(h, pr_id, "Where does sort reach the database?")
        _drain(h)

        chat_requests = h.anthropic.requests[before:]
        assert len(chat_requests) == 2
        # The second request replays the first answer exactly, then the tool result.
        second = chat_requests[1]["messages"]
        assert [m["role"] for m in second] == ["user", "assistant", "user"]
        assert second[1]["content"][-1]["type"] == "tool_use"
        result = second[2]["content"][0]
        assert result["type"] == "tool_result"
        assert '    query = f"SELECT * FROM orders ORDER BY {sort}"' in result["content"]
        # Cached context pack identical to the review's.
        assert chat_requests[0]["system"][0] == h.agent_requests()["security"]["system"][0]
        assert chat_requests[0]["tools"][0]["name"] == "read_file"

        with h.sessions() as session:
            view = chat_view(session, pr_id)
            calls = session.scalars(select(LlmCall).where(LlmCall.purpose == "chat")).all()
        assert view["conversation_id"] == conversation_id
        assert [item["kind"] for item in view["items"]] == [
            "question",
            "answer",
            "activity",
            "answer",
        ]
        assert view["items"][2]["text"] == "read api.py:1-11"
        assert (
            view["items"][3]["text"] == "The sort value goes straight into the query at `api.py:6`."
        )
        assert view["pending"] is False
        assert view["error"] is None
        assert len(calls) == 2
        assert view["cost_usd"] > 0

    def test_follow_up_continues_the_history(self, h: Harness) -> None:
        pr_id = _analysed(h)
        first = _ask(h, pr_id, "First?")
        _drain(h)
        before = len(h.anthropic.requests)
        assert _ask(h, pr_id, "And then?") == first
        _drain(h)
        follow_up = h.anthropic.requests[before]["messages"]
        assert [m["role"] for m in follow_up] == ["user", "assistant", "user", "assistant", "user"]

    def test_question_about_selected_lines_quotes_them(self, h: Harness) -> None:
        pr_id = _analysed(h)
        context = {"path": "api.py", "side": "RIGHT", "start_line": 5, "end_line": 6}
        _ask(h, pr_id, "Is this safe?", context=context)
        with h.sessions() as session:
            question = session.scalars(
                select(ChatMessage).where(ChatMessage.role == "user")
            ).first()
            assert question is not None
            text = question.content[0]["text"]
            assert question.context == {**context, "question": "Is this safe?"}
        assert text.startswith("About `api.py:5-6` (head):")
        assert '     6 |     query = f"SELECT * FROM orders ORDER BY {sort}"' in text
        assert text.endswith("Is this safe?")

    def test_bad_selection(self, h: Harness) -> None:
        pr_id = _analysed(h)
        with pytest.raises(ChatError, match="not in the file"):
            _ask(
                h,
                pr_id,
                "?",
                context={"path": "api.py", "side": "RIGHT", "start_line": 90, "end_line": 91},
            )

    def test_one_question_at_a_time(self, h: Harness) -> None:
        pr_id = _analysed(h)
        _ask(h, pr_id, "One")
        with pytest.raises(ChatError, match="wait for the current answer"):
            _ask(h, pr_id, "Two")
        assert _ask(h, pr_id, "Fresh", new_conversation=True) > 0

    def test_needs_an_analysis(self, h: Harness) -> None:
        with session_scope(h.sessions) as session:
            pr_id = get_or_create_pr(session, h.services, parse_pr_ref(h.url)).id
        with pytest.raises(ChatError, match="analyse the PR"):
            _ask(h, pr_id, "Anything?")
        with pytest.raises(ChatError, match="empty"):
            _ask(h, pr_id, "   ")

    def test_new_commits_start_a_new_conversation(self, h: Harness) -> None:
        pr_id = _analysed(h)
        first = _ask(h, pr_id, "Before")
        _drain(h)
        h.push_new_commit()
        with session_scope(h.sessions) as session:
            pr = session.get(PullRequest, pr_id)
            assert pr is not None
            run_id = queue_analysis(session, h.services, pr).id
        run_analysis(h.services, run_id)
        with h.sessions() as session:
            assert chat_view(session, pr_id)["stale"] is True
        assert _ask(h, pr_id, "After") != first

    def test_refusal_and_errors_are_reported(self, tmp_path: Path) -> None:
        refusal = Reply(
            blocks=[], stop_reason="refusal", stop_details={"type": "refusal", "category": "cyber"}
        )
        h = Harness(tmp_path, Scenario(chat_replies=[refusal]))
        pr_id = _analysed(h)
        conversation_id = _ask(h, pr_id, "Explain the exploit")
        _drain(h)
        with h.sessions() as session:
            conversation = session.get(Conversation, conversation_id)
            assert conversation is not None
            assert conversation.error == "The model declined to answer (cyber)."
            # An empty refused turn is not stored, so the history stays valid.
            assert [m.role for m in conversation.messages] == ["user"]

        h.scenario.chat_replies = [Reply.error(400, "invalid_request_error")]
        _ask(h, pr_id, "Again")
        _drain(h)
        with h.sessions() as session:
            assert "BadRequestError" in (chat_view(session, pr_id)["error"] or "")

    def test_cut_off_answer(self, tmp_path: Path) -> None:
        h = Harness(
            tmp_path,
            Scenario(chat_replies=[Reply(blocks=[("text", "partial")], stop_reason="max_tokens")]),
        )
        pr_id = _analysed(h)
        conversation_id = _ask(h, pr_id, "Long?")
        _drain(h)
        with h.sessions() as session:
            conversation = session.get(Conversation, conversation_id)
            assert conversation is not None
            assert conversation.error is not None
            assert conversation.error.startswith("The answer was cut off")

    def test_tool_budget(self, tmp_path: Path) -> None:
        call = json.dumps({"id": "t", "name": "list_files", "input": {"path_prefix": ""}})
        replies = [
            Reply(blocks=[("tool_use", call.replace('"t"', f'"t{i}"'))], stop_reason="tool_use")
            for i in range(MAX_TOOL_ROUNDS)
        ]
        h = Harness(tmp_path, Scenario(chat_replies=replies))
        pr_id = _analysed(h)
        before = len(h.anthropic.requests)
        conversation_id = _ask(h, pr_id, "Keep looking")
        answer(h.services, conversation_id)
        requests = h.anthropic.requests[before:]
        assert len(requests) == MAX_TOOL_ROUNDS
        assert requests[-1]["tool_choice"] == {"type": "none"}
        assert all("tool_choice" not in r for r in requests[:-1])
        with h.sessions() as session:
            conversation = session.get(Conversation, conversation_id)
            assert conversation is not None
            assert (conversation.error or "").startswith(f"Stopped after {MAX_TOOL_ROUNDS} rounds")
            assert conversation.messages[-1].role == "user"  # every tool call has its result


class TestChatApi:
    def test_ask_and_read(self, h: Harness) -> None:
        config = SecurityConfig("t", frozenset({"testserver"}), frozenset({"http://testserver"}))
        client = TestClient(
            create_app(h.services, config),
            headers={"x-assay-token": "t", "origin": "http://testserver"},
        )
        pr_id = _analysed(h)
        assert client.get(f"/api/prs/{pr_id}/chat").json()["conversation_id"] is None
        response = client.post(
            f"/api/prs/{pr_id}/chat",
            json={
                "question": "Why?",
                "context": {"path": "api.py", "side": "RIGHT", "start_line": 6, "end_line": 5},
            },
        )
        assert response.status_code == 200
        pending = client.get(f"/api/prs/{pr_id}/chat").json()
        assert pending["pending"] is True
        assert pending["items"][0]["context"] == {
            "path": "api.py",
            "side": "RIGHT",
            "start_line": 5,
            "end_line": 6,
        }
        assert pending["items"][0]["text"] == "Why?"
        assert client.post(f"/api/prs/{pr_id}/chat", json={"question": "Again"}).status_code == 409
        _drain(h)
        done = client.get(f"/api/prs/{pr_id}/chat").json()
        assert done["items"][-1]["kind"] == "answer"
        bad = client.post(
            f"/api/prs/{pr_id}/chat",
            json={
                "question": "x",
                "context": {"path": "../x", "side": "RIGHT", "start_line": 1, "end_line": 1},
            },
        )
        assert bad.status_code == 422
        assert client.post("/api/prs/999/chat", json={"question": "x"}).status_code == 404
        assert client.post(f"/api/prs/{pr_id}/chat", json={"question": ""}).status_code == 422
