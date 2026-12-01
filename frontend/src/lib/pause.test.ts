import { describe, expect, it } from "vitest";

import { pausedLabel, pausedMessage, resumeTime } from "./pause";

// Tuesday 1 December 2026, 11:30 on the reader's clock.
const NOW = new Date(2026, 11, 1, 11, 30);

function at(day: number, hour: number, minute: number): string {
  return new Date(2026, 11, day, hour, minute).toISOString();
}

describe("resumeTime", () => {
  it("today", () => {
    expect(resumeTime(at(1, 15, 20), NOW)).toBe("15:20");
    expect(resumeTime(at(1, 9, 5), NOW)).toBe("09:05");
  });

  it("tomorrow", () => {
    expect(resumeTime(at(2, 0, 30), NOW)).toBe("00:30 tomorrow");
  });

  it("within the week, by its day", () => {
    expect(resumeTime(at(7, 15, 0), NOW)).toBe("Mon 15:00");
  });

  it("further off, by its date", () => {
    expect(resumeTime(at(9, 15, 0), NOW)).toBe("9/12 15:00");
  });

  it("an unreadable time", () => {
    expect(resumeTime("soon", NOW)).toBe("the reset");
  });
});

describe("pausedMessage", () => {
  it("says when it carries on", () => {
    expect(pausedMessage(at(1, 15, 20), NOW)).toBe("Paused until 15:20: usage limit reached. It carries on by itself.");
  });
});

describe("pausedLabel", () => {
  it("with and without the time", () => {
    expect(pausedLabel(at(1, 15, 20), NOW)).toBe("Paused until 15:20");
    expect(pausedLabel(null, NOW)).toBe("Paused");
    expect(pausedLabel(undefined, NOW)).toBe("Paused");
  });
});
