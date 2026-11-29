import "@testing-library/jest-dom/vitest";
import { configure } from "@testing-library/react";

// jsdom does no layout, so it has no scrollIntoView; components call it to bring a selection into view.
Element.prototype.scrollIntoView = () => undefined;

// The gate runs many jsdom workers at once, and under that load a findBy can need more than the
// default second for a chain of mocked calls and re-renders to settle.
configure({ asyncUtilTimeout: 3000 });
