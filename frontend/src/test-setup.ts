import "@testing-library/jest-dom/vitest";

// jsdom does no layout, so it has no scrollIntoView; components call it to bring a selection into view.
Element.prototype.scrollIntoView = () => undefined;
