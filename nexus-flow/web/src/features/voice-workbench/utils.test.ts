import { describe, expect, it } from "vitest";
import { validateVoiceFile } from "./utils";
import {
  defaultVoiceParameters,
  validateVoiceParameters,
} from "./VoiceParameterForm";

describe("voice workbench helpers", () => {
  it("rejects unsupported and oversized material before upload", () => {
    expect(validateVoiceFile(new File(["text"], "notes.txt"))).toMatch(/仅支持/);
    const oversized = new File([new Uint8Array(50 * 1024 * 1024 + 1)], "voice.wav", {
      type: "audio/wav",
    });
    expect(validateVoiceFile(oversized)).toMatch(/50 MiB/);
  });

  it("validates dynamic numeric and enum parameters", () => {
    const schema = {
      type: "object" as const,
      required: ["speed"],
      properties: {
        speed: { type: "number", title: "语速", default: 1, minimum: 0.5, maximum: 2 },
        format: { type: "string", title: "格式", default: "wav", enum: ["wav", "mp3"] },
      },
    };
    expect(defaultVoiceParameters(schema)).toEqual({ speed: 1, format: "wav" });
    expect(validateVoiceParameters(schema, { speed: 0.2, format: "wav" })).toMatch(/不能小于/);
    expect(validateVoiceParameters(schema, { speed: 1, format: "flac" })).toMatch(/不在允许范围/);
    expect(validateVoiceParameters(schema, { speed: 1, format: "wav" })).toBeNull();
  });
});
