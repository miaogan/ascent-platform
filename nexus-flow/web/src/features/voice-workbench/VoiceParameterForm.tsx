import type { VoiceParameterSchema } from "../../types";

function inputValue(value: unknown): string {
  if (value === undefined || value === null) return "";
  return String(value);
}

export default function VoiceParameterForm({
  schema,
  values,
  onChange,
  disabled = false,
}: {
  schema: VoiceParameterSchema;
  values: Record<string, unknown>;
  onChange: (next: Record<string, unknown>) => void;
  disabled?: boolean;
}) {
  const entries = Object.entries(schema.properties ?? {});
  if (entries.length === 0) {
    return <p className="text-[11px] text-slate-500">此模式没有额外参数。</p>;
  }
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      {entries.map(([name, property]) => {
        const value = values[name];
        const label = property.title || name;
        const hint =
          property.description ||
          [
            property.minimum !== undefined ? `最小 ${property.minimum}` : "",
            property.maximum !== undefined ? `最大 ${property.maximum}` : "",
          ]
            .filter(Boolean)
            .join(" · ");
        return (
          <label key={name} className="block text-[10px] text-slate-500">
            {label}
            {schema.required?.includes(name) && <span className="ml-0.5 text-rose-300">*</span>}
            {property.enum ? (
              <select
                value={inputValue(value)}
                disabled={disabled}
                onChange={(event) =>
                  onChange({ ...values, [name]: event.target.value })
                }
                className="mt-1 w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200 outline-none focus:border-accent/40 disabled:opacity-50"
              >
                {property.enum.map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            ) : property.type === "boolean" ? (
              <input
                type="checkbox"
                checked={Boolean(value)}
                disabled={disabled}
                onChange={(event) =>
                  onChange({ ...values, [name]: event.target.checked })
                }
                className="mt-2 block accent-[color:var(--accent)]"
              />
            ) : (
              <input
                type={property.type === "number" || property.type === "integer" ? "number" : "text"}
                step={property.type === "integer" ? 1 : "any"}
                min={property.minimum}
                max={property.maximum}
                value={inputValue(value)}
                disabled={disabled}
                onChange={(event) => {
                  const raw = event.target.value;
                  const next =
                    raw === ""
                      ? ""
                      : property.type === "number" || property.type === "integer"
                        ? Number(raw)
                        : raw;
                  onChange({ ...values, [name]: next });
                }}
                className="mt-1 w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200 outline-none focus:border-accent/40 disabled:opacity-50"
              />
            )}
            {hint && <span className="mt-1 block text-[9px] text-slate-600">{hint}</span>}
          </label>
        );
      })}
    </div>
  );
}

export function defaultVoiceParameters(
  schema: VoiceParameterSchema,
): Record<string, unknown> {
  return Object.fromEntries(
    Object.entries(schema.properties ?? {}).map(([name, property]) => [
      name,
      property.default ?? (property.type === "boolean" ? false : ""),
    ]),
  );
}

export function validateVoiceParameters(
  schema: VoiceParameterSchema,
  values: Record<string, unknown>,
): string | null {
  for (const [name, property] of Object.entries(schema.properties ?? {})) {
    const value = values[name];
    if (
      schema.required?.includes(name) &&
      (value === undefined || value === null || value === "")
    ) {
      return `${property.title || name} 为必填项`;
    }
    if (value === "" || value === undefined || value === null) continue;
    if (property.type === "number" || property.type === "integer") {
      const number = Number(value);
      if (!Number.isFinite(number)) return `${property.title || name} 必须是数字`;
      if (property.type === "integer" && !Number.isInteger(number)) {
        return `${property.title || name} 必须是整数`;
      }
      if (property.minimum !== undefined && number < property.minimum) {
        return `${property.title || name} 不能小于 ${property.minimum}`;
      }
      if (property.maximum !== undefined && number > property.maximum) {
        return `${property.title || name} 不能大于 ${property.maximum}`;
      }
    }
    if (property.enum && !property.enum.includes(String(value))) {
      return `${property.title || name} 不在允许范围内`;
    }
  }
  return null;
}
