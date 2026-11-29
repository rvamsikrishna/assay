/** A repository's settings against the defaults in Settings > Reviews: its own choice, or "default". */

export const USE_DEFAULT = "default";

export type Choice<T> = T | typeof USE_DEFAULT;

/** What a repository's control shows as picked: its own value, or "default" when it has none. */
export function ownChoice<T>(own: T | null): Choice<T> {
  return own ?? USE_DEFAULT;
}

/** The "Use default" option's text, naming what the default is now. */
export function defaultLabel(current: string): string {
  return `Use default (${current})`;
}

/** The label of a named level, such as "Medium" for medium; the name if it is not listed. */
export function levelLabel(levels: readonly { name: string; label: string }[], name: string): string {
  return levels.find((level) => level.name === name)?.label ?? name;
}

export function onOff(on: boolean): string {
  return on ? "on" : "off";
}
