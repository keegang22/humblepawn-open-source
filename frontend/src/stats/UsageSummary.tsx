import type { ModelUsage } from "../types/api";
import { formatCost } from "./filters";

const number = new Intl.NumberFormat("en-US");

function recordedCost(usd: number): string {
  const [whole, fraction] = formatCost(usd).split(".");
  return `${whole}.${fraction.padEnd(8, "0")}`;
}

export function UsageSummary({ usage }: { usage: ModelUsage[] }) {
  const total = usage.reduce((sum, row) => sum + row.cost_usd, 0);
  return (
    <section className="min-w-0 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="recorded-api-usage" className="text-base font-semibold">Recorded API usage</h2>
        {usage.length > 0 && <strong className="text-right whitespace-nowrap tabular-nums">{recordedCost(total)} USD</strong>}
      </div>
      <p className="mt-1 text-xs text-[var(--text-secondary)]">
        Dates filter responses by UTC day. Platform, game range and time controls only filter games.
      </p>
      {usage.length === 0 ? (
        <p className="mt-3 text-sm text-[var(--text-secondary)]">No API calls recorded for these dates.</p>
      ) : (
        <>
          <div role="region" aria-labelledby="recorded-api-usage" tabIndex={0} className="mt-4 max-w-full overflow-x-auto">
            <table className="w-full whitespace-nowrap text-right text-xs tabular-nums">
              <thead className="text-[var(--text-secondary)]">
                <tr>
                  {["Model · key", "Calls", "Input", "Cached", "Output", "Reasoning", "Cost"].map((label, i) =>
                    <th key={label} scope="col" className={i === 0 ? "py-2 text-left" : "py-2 pl-4"}>{label}</th>)}
                </tr>
              </thead>
              <tbody>
                {usage.map(row => (
                  <tr key={`${row.provider}/${row.model_id}/${row.funding}`} className="border-t border-[var(--border-subtle)]">
                    <th scope="row" className="py-2 text-left">
                      {row.model_id}
                      <div className="font-normal text-[var(--text-secondary)]">
                        {row.provider === "openai" ? "OpenAI API" : "Gemini"} · {row.funding === "byok" ? "Your key" : "Server key"}
                      </div>
                    </th>
                    {[row.calls, row.input_tokens, row.cached_tokens, row.output_tokens, row.reasoning_tokens].map((value, i) =>
                      <td key={i} className="pl-4">{value === null ? "—" : number.format(value)}</td>)}
                    <td className="pl-4 text-right font-semibold whitespace-nowrap tabular-nums">{recordedCost(row.cost_usd)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="mt-2 text-xs text-[var(--text-secondary)]">
            Input includes cached tokens. Output includes billed reasoning or thinking tokens.
            Costs use recorded provider responses and the rates in effect for each call.
          </p>
        </>
      )}
    </section>
  );
}
