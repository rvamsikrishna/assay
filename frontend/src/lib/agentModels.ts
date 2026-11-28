import type { AgentList, AgentSummary } from "../types";

type ModelFacts = Pick<AgentList, "default_model" | "combined_model" | "input_prices" | "combines">;

function joinLevels(levels: string[]): string {
  if (levels.length <= 1) return levels.join("");
  return `${levels.slice(0, -1).join(", ")} and ${levels[levels.length - 1]}`;
}

function ratio(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(1);
}

/** What an agent's own model means for a review, in plain sentences; null when it has none.

    A model of its own matters only where the agent is asked on its own: in the combined call
    it runs on the combined model. On its own, a model other than the other reviewers' cannot
    read the PR they have cached, so each review writes that copy again. */
export function modelNote(agent: Pick<AgentSummary, "together_at">, model: string | null, facts: ModelFacts): string | null {
  if (!model || model === facts.default_model) return null;
  const together = facts.combines ? agent.together_at : [];
  const notes: string[] = [];
  if (together.length > 0) {
    notes.push(
      `At ${joinLevels(together)} effort this agent is asked together with others on ${facts.combined_model}, so ${model} is used only at the other levels.`,
    );
  }
  const own = facts.input_prices[model];
  const base = facts.input_prices[facts.default_model];
  const dearer = own !== undefined && base !== undefined && base > 0 && own > base;
  notes.push(
    `On its own it cannot reuse the copy of the PR the other reviewers cached on ${facts.default_model}, so each review writes it again` +
      (dearer ? `, and its tokens cost ${ratio(own / base)}× as much.` : "."),
  );
  return notes.join(" ");
}

/** The agents with a model of their own. */
export function withOwnModel(agents: Pick<AgentSummary, "model">[], defaultModel: string): number {
  return agents.filter((a) => a.model !== null && a.model !== "" && a.model !== defaultModel).length;
}
