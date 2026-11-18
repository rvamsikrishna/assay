import { useState } from "react";

import { contextApi } from "../api";
import { errorMessage } from "../lib/format";
import type { Note } from "../types";
import { Markdown } from "./Markdown";

interface Props {
  notes: Note[];
  /** null for workspace notes. */
  repoId: number | null;
  onChanged: () => void;
}

function NoteItem({ note, onChanged }: { note: Note; onChanged: () => void }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(note.text);
  const [error, setError] = useState<string | null>(null);

  const run = (action: () => Promise<unknown>): void => {
    setError(null);
    action().then(
      () => {
        setEditing(false);
        onChanged();
      },
      (err: unknown) => {
        setError(errorMessage(err));
      },
    );
  };

  return (
    <li className="note" data-testid={`note-${note.id}`}>
      {editing ? (
        <>
          <textarea
            aria-label="Note text"
            value={text}
            rows={3}
            onChange={(e) => {
              setText(e.target.value);
            }}
          />
          <div className="actions">
            <button type="button" className="primary" disabled={!text.trim()} onClick={() => { run(() => contextApi.editNote(note.id, text)); }}>
              Save
            </button>
            <button
              type="button"
              onClick={() => {
                setText(note.text);
                setEditing(false);
              }}
            >
              Cancel
            </button>
          </div>
        </>
      ) : (
        <>
          <Markdown text={note.text} />
          <div className="actions small">
            {note.origin === "chat" && <span className="muted">saved from chat</span>}
            <button
              type="button"
              className="link-button"
              onClick={() => {
                setText(note.text);
                setEditing(true);
              }}
            >
              Edit
            </button>
            <button type="button" className="link-button" onClick={() => { run(() => contextApi.deleteNote(note.id)); }}>
              Delete
            </button>
          </div>
        </>
      )}
      {error && <p className="error">{error}</p>}
    </li>
  );
}

export function NotesEditor({ notes, repoId, onChanged }: Props) {
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);

  const add = (): void => {
    setError(null);
    contextApi.addNote(repoId, text).then(
      () => {
        setText("");
        onChanged();
      },
      (err: unknown) => {
        setError(errorMessage(err));
      },
    );
  };

  return (
    <div className="notes-editor">
      {notes.length === 0 && <p className="muted">No notes yet.</p>}
      <ul className="notes">
        {notes.map((note) => (
          <NoteItem key={note.id} note={note} onChanged={onChanged} />
        ))}
      </ul>
      <textarea
        aria-label="New note"
        placeholder="A rule or fact the code does not state, e.g. “Refunds are only issued within 30 days.”"
        value={text}
        rows={2}
        onChange={(e) => {
          setText(e.target.value);
        }}
      />
      <div className="actions">
        <button type="button" className="primary" disabled={!text.trim()} onClick={add}>
          Add note
        </button>
        {error && <span className="error">{error}</span>}
      </div>
    </div>
  );
}
