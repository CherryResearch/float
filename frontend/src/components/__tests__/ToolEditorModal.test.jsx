import { describe, expect, it, vi } from "vitest";
import { useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";

vi.mock("../../main", () => {
  const React = require("react");
  return {
    GlobalContext: React.createContext({
      state: {
        backendMode: "api",
        apiModel: "test-model",
        localModel: "local-model",
        serverModel: "",
      },
    }),
  };
});

import ToolArgsForm, { preferredSchemaInputType } from "../ToolArgsForm";
import { validateArgsAgainstSchema } from "../ToolEditorModal";

const flexibleTaskSchema = {
  type: "object",
  required: ["title", "start_time"],
  properties: {
    title: { type: "string" },
    start_time: { type: ["number", "string", "object"] },
    duration_minutes: { type: ["integer", "number", "string"] },
  },
};

describe("ToolEditorModal schema validation", () => {
  it.each([",", "\n"])("preserves the typed string-list separator %j while editing", (separator) => {
    const schema = {
      type: "object",
      properties: { tags: { type: "array", items: { type: "string" } } },
    };
    function Editor() {
      const [args, setArgs] = useState({ tags: ["one"] });
      return <>
        <ToolArgsForm schema={schema} value={args} onChange={setArgs} />
        <output>{JSON.stringify(args.tags)}</output>
      </>;
    }
    render(<Editor />);
    const field = screen.getByRole("textbox");
    fireEvent.change(field, { target: { value: field.value + separator } });
    expect(field.value).toBe(`one${separator}`);
    fireEvent.change(field, { target: { value: field.value + "two" } });
    expect(screen.getByRole("status").textContent).toBe('["one","two"]');
    fireEvent.blur(field);
    expect(field.value).toBe("one\ntwo");
  });

  it("accepts any declared union type for flexible task times", () => {
    expect(
      validateArgsAgainstSchema(flexibleTaskSchema, {
        title: "Check the oven",
        start_time: "tomorrow at 5pm",
      }).ok,
    ).toBe(true);

    expect(
      validateArgsAgainstSchema(flexibleTaskSchema, {
        title: "Check the oven",
        start_time: 1774241400,
      }).ok,
    ).toBe(true);

    expect(
      validateArgsAgainstSchema(flexibleTaskSchema, {
        title: "Check the oven",
        start_time: { date: "2026-04-24", time: "17:00", timezone: "America/Vancouver" },
      }).ok,
    ).toBe(true);
  });

  it("prefers a text input for flexible time unions unless a value already has a richer type", () => {
    expect(preferredSchemaInputType(["number", "string", "object"], undefined)).toBe("string");
    expect(
      preferredSchemaInputType(["number", "string", "object"], {
        date: "2026-04-24",
        time: "17:00",
      }),
    ).toBe("object");
  });

  it("still rejects values outside the declared union", () => {
    const result = validateArgsAgainstSchema(flexibleTaskSchema, {
      title: "Check the oven",
      start_time: true,
    });

    expect(result.ok).toBe(false);
    expect(result.message).toMatch(/number, a string, or an object/i);
  });
});
