import { defaultLabel, onOff, USE_DEFAULT } from "../lib/reviewDefaults";

interface Level<N extends string> {
  name: N;
  label: string;
  description: string;
}

/**
 * One of a list of levels (strictness, review effort) as radio buttons. With `defaultName`, a
 * first option follows the default from Settings > Reviews and says what it is now.
 */
export function LevelChoice<N extends string>({
  label,
  name,
  levels,
  value,
  defaultName,
  onChoose,
}: {
  label: string;
  name: string;
  levels: readonly Level<N>[];
  value: N | typeof USE_DEFAULT;
  defaultName?: string;
  onChoose: (value: N | typeof USE_DEFAULT) => void;
}) {
  return (
    <div className="strictness-options" role="radiogroup" aria-label={label}>
      {defaultName !== undefined && (
        <label>
          <input
            type="radio"
            name={name}
            checked={value === USE_DEFAULT}
            onChange={() => {
              onChoose(USE_DEFAULT);
            }}
          />{" "}
          <strong>{defaultLabel(defaultName)}</strong>{" "}
          <span className="muted small">Follows Settings &gt; Reviews.</span>
        </label>
      )}
      {levels.map((level) => (
        <label key={level.name}>
          <input
            type="radio"
            name={name}
            checked={value === level.name}
            onChange={() => {
              onChoose(level.name);
            }}
          />{" "}
          <strong>{level.label}</strong> <span className="muted small">{level.description}</span>
        </label>
      ))}
    </div>
  );
}

/** On, off, or the default from Settings > Reviews, for a repository's on/off setting. */
export function SwitchChoice({
  label,
  name,
  value,
  defaultOn,
  onChoose,
}: {
  label: string;
  name: string;
  value: boolean | typeof USE_DEFAULT;
  defaultOn: boolean;
  onChoose: (value: boolean | typeof USE_DEFAULT) => void;
}) {
  const options: [boolean | typeof USE_DEFAULT, string][] = [
    [USE_DEFAULT, defaultLabel(onOff(defaultOn))],
    [true, "On"],
    [false, "Off"],
  ];
  return (
    <div className="row wrap switch-choice" role="radiogroup" aria-label={label}>
      {options.map(([option, text]) => (
        <label key={String(option)}>
          <input
            type="radio"
            name={name}
            checked={value === option}
            onChange={() => {
              onChoose(option);
            }}
          />{" "}
          {text}
        </label>
      ))}
    </div>
  );
}
