import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";

import { STATE_FILTERS, type StateFilter } from "../lib/prList";
import { Icon, type IconName } from "./Icon";

const OPTIONS: Record<StateFilter, { label: string; icon: IconName }> = {
  open: { label: "Open", icon: "pr-open" },
  draft: { label: "Drafts", icon: "pr-draft" },
  merged: { label: "Merged", icon: "pr-merged" },
  closed: { label: "Closed", icon: "pr-closed" },
  all: { label: "Any state", icon: "layers" },
};

interface Props {
  value: StateFilter;
  /** How many PRs each choice would show, so PRs the current choice hides are still in sight. */
  counts: Record<StateFilter, number>;
  onChange: (state: StateFilter) => void;
}

/**
 * The dashboard's PR state filter. A list box rather than a native select, which cannot hold
 * icons: each state shows GitHub's icon and colour for it, and how many PRs it would show.
 */
// The space between a label and its count is for screen readers ("Merged 1"); in the flex row
// it takes no room.
export function StateSelect({ value, counts, onChange }: Props) {
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const id = useId();
  const box = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLUListElement>(null);

  useEffect(() => {
    if (!open) return;
    list.current?.focus();
    const onPointer = (event: MouseEvent): void => {
      if (!(event.target instanceof Node) || !box.current?.contains(event.target)) setOpen(false);
    };
    document.addEventListener("mousedown", onPointer);
    return () => {
      document.removeEventListener("mousedown", onPointer);
    };
  }, [open]);

  const show = (): void => {
    setActive(STATE_FILTERS.indexOf(value));
    setOpen(true);
  };
  const close = (): void => {
    setOpen(false);
    button.current?.focus();
  };
  const choose = (state: StateFilter | undefined): void => {
    if (state !== undefined) onChange(state);
    close();
  };

  // Both handlers stop the key here, so the page's j, k and Enter shortcuts don't act on it too.
  const onButtonKey = (event: KeyboardEvent): void => {
    if (!["ArrowDown", "ArrowUp", "Enter", " "].includes(event.key)) return;
    event.preventDefault();
    event.stopPropagation();
    show();
  };
  const onListKey = (event: KeyboardEvent): void => {
    event.stopPropagation();
    const last = STATE_FILTERS.length - 1;
    switch (event.key) {
      case "ArrowDown":
        setActive((i) => Math.min(last, i + 1));
        break;
      case "ArrowUp":
        setActive((i) => Math.max(0, i - 1));
        break;
      case "Home":
        setActive(0);
        break;
      case "End":
        setActive(last);
        break;
      case "Enter":
      case " ":
        choose(STATE_FILTERS[active]);
        break;
      case "Escape":
        close();
        break;
      case "Tab":
        // Focus moves on as usual; the list just closes behind it.
        setOpen(false);
        return;
      default:
        return;
    }
    event.preventDefault();
  };

  const current = OPTIONS[value];
  return (
    <div className="state-select" ref={box}>
      <button
        ref={button}
        type="button"
        className={`select state-button state-${value}`}
        aria-haspopup="listbox"
        aria-expanded={open}
        onClick={() => {
          if (open) close();
          else show();
        }}
        onKeyDown={onButtonKey}
      >
        <span className="sr-only">PR state:</span>{" "}
        <Icon name={current.icon} size="sm" className="state-icon" />
        <span>{current.label}</span>{" "}
        <span className="state-count">{counts[value]}</span>
      </button>
      {open && (
        <ul
          ref={list}
          role="listbox"
          aria-label="PR state"
          tabIndex={-1}
          className="state-menu"
          aria-activedescendant={`${id}-${STATE_FILTERS[active] ?? value}`}
          onKeyDown={onListKey}
        >
          {STATE_FILTERS.map((state, i) => (
            <li
              key={state}
              id={`${id}-${state}`}
              role="option"
              aria-selected={state === value}
              className={`state-option state-${state}${i === active ? " is-active" : ""}`}
              onMouseEnter={() => {
                setActive(i);
              }}
              onClick={() => {
                choose(state);
              }}
            >
              <Icon name={OPTIONS[state].icon} size="sm" className="state-icon" />
              <span className="state-label">{OPTIONS[state].label}</span>{" "}
              <span className="state-count">{counts[state]}</span>
              <span className="state-check">{state === value && <Icon name="check" size="sm" />}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
