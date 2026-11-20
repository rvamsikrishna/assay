import { useTheme, type Theme } from "../lib/theme";
import { Icon, type IconName } from "./Icon";

const OPTIONS: { value: Theme; label: string; icon: IconName }[] = [
  { value: "system", label: "System", icon: "monitor" },
  { value: "light", label: "Light", icon: "sun" },
  { value: "dark", label: "Dark", icon: "moon" },
];

/** Three toggle buttons: icons only in the top bar, with words in Settings. */
export function ThemeSwitch({ showLabels = false }: { showLabels?: boolean }) {
  const [theme, setTheme] = useTheme();
  return (
    <div className="theme-switch" role="group" aria-label="Theme">
      {OPTIONS.map((o) => (
        <button
          key={o.value}
          type="button"
          aria-pressed={theme === o.value}
          aria-label={showLabels ? undefined : o.value === "system" ? "Use system theme" : `${o.label} theme`}
          title={o.label}
          onClick={() => {
            setTheme(o.value);
          }}
        >
          <Icon name={o.icon} />
          {showLabels && <span>{o.label}</span>}
        </button>
      ))}
    </div>
  );
}

/** The Assay mark: a hallmark punch with two lines of code, the shorter one in brass. */
export function AssayMark({ size = 22 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden="true" className="assay-mark">
      <path className="mark-ink" d="M10 2H22L30 10V22L22 30H10L2 22V10Z" />
      <rect className="mark-paper" x="8" y="10" width="16" height="4" rx="1" />
      <rect className="mark-brass" x="8" y="18" width="10" height="4" rx="1" />
    </svg>
  );
}
