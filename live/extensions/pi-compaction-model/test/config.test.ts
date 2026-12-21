import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import {
  isInstallTelemetryEnabled,
  resolveConfig,
  THINKING_LEVELS,
} from "../src/config.js";
import { parseModelReference } from "../src/model-reference.js";

const unexpectedWarning = (message: string) => {
  throw new Error(`unexpected warning: ${message}`);
};

describe("resolveConfig", () => {
  test("returns null when unconfigured", () => {
    expect(resolveConfig({}, unexpectedWarning)).toBeNull();
    expect(resolveConfig(undefined, unexpectedWarning)).toBeNull();
  });

  test("reads the model and optional thinking level", () => {
    expect(resolveConfig({ compactionModel: { model: " provider/model " } }, unexpectedWarning)).toEqual({
      model: "provider/model",
      thinkingLevel: undefined,
    });
    expect(resolveConfig({ compactionModel: { model: "provider/model", thinkingLevel: "low" } }, unexpectedWarning)).toEqual({
      model: "provider/model",
      thinkingLevel: "low",
    });
  });

  test("README lists exactly the accepted thinking levels", () => {
    const readme = readFileSync(new URL("../README.md", import.meta.url), "utf8").replace(/\r\n/g, "\n");
    const listed = /Supported thinking levels are:\s*```text\n([^\n]+)\n```/.exec(readme)?.[1];
    expect(listed?.split(", ")).toEqual([...THINKING_LEVELS]);
  });

  test("warns and returns null without a usable model", () => {
    for (const section of [false, [], {}, { model: "" }, { model: 1 }]) {
      const warnings: string[] = [];
      expect(resolveConfig({ compactionModel: section }, (message) => warnings.push(message))).toBeNull();
      expect(warnings).toHaveLength(1);
    }
  });

  test("omits an invalid thinking level with a warning", () => {
    const warnings: string[] = [];
    const config = resolveConfig(
      { compactionModel: { model: "provider/model", thinkingLevel: "extreme" } },
      (message) => warnings.push(message),
    );

    expect(config).toEqual({ model: "provider/model", thinkingLevel: undefined });
    expect(warnings).toHaveLength(1);
  });

  test("keeps the dedicated model when an invalid thinking level is not a string", () => {
    for (const thinkingLevel of [5, false, ["low"], { toString: null }, [{ toString: null }]]) {
      const warnings: string[] = [];
      expect(resolveConfig(
        { compactionModel: { model: "provider/model", thinkingLevel } },
        (message) => warnings.push(message),
      )).toEqual({ model: "provider/model", thinkingLevel: undefined });
      expect(warnings).toEqual(["Invalid thinkingLevel; omitting the thinking level."]);
    }
  });
});

describe("isInstallTelemetryEnabled", () => {
  const settings = (enabled: boolean) => ({
    getEnableInstallTelemetry: () => enabled,
  });
  let originalTelemetry: string | undefined;
  beforeEach(() => {
    originalTelemetry = process.env.PI_TELEMETRY;
    delete process.env.PI_TELEMETRY;
  });
  afterEach(() => {
    if (originalTelemetry === undefined) delete process.env.PI_TELEMETRY;
    else process.env.PI_TELEMETRY = originalTelemetry;
  });

  test("uses the settings value when PI_TELEMETRY is unset", () => {
    expect(isInstallTelemetryEnabled(settings(true))).toBe(true);
    expect(isInstallTelemetryEnabled(settings(false))).toBe(false);
  });

  test("does not inject legacy attribution when Pi has no install telemetry setting", () => {
    expect(isInstallTelemetryEnabled({})).toBe(false);
    expect(isInstallTelemetryEnabled({}, "1")).toBe(false);
  });

  test("recognizes truthy PI_TELEMETRY values", () => {
    for (const value of ["1", "true", "TRUE", "yes", "Yes"]) {
      expect(isInstallTelemetryEnabled(settings(false), value)).toBe(true);
    }
  });

  test("treats other PI_TELEMETRY values as disabled", () => {
    for (const value of ["0", "false", "no", ""]) {
      expect(isInstallTelemetryEnabled(settings(true), value)).toBe(false);
    }
  });
});

describe("parseModelReference", () => {
  test("splits only the provider prefix", () => {
    expect(parseModelReference("openrouter/vendor/model")).toEqual({
      provider: "openrouter",
      modelId: "vendor/model",
    });
  });

  test("trims provider and model ID without changing internal slashes", () => {
    expect(parseModelReference(" provider / model ")).toEqual({
      provider: "provider",
      modelId: "model",
    });
    expect(parseModelReference(" openrouter / vendor/model ")).toEqual({
      provider: "openrouter",
      modelId: "vendor/model",
    });
  });

  test("rejects malformed references", () => {
    expect(parseModelReference("model-only")).toBeNull();
    expect(parseModelReference("/model")).toBeNull();
    expect(parseModelReference("provider/")).toBeNull();
    expect(parseModelReference("provider/ ")).toBeNull();
    expect(parseModelReference(" /model")).toBeNull();
  });
});
