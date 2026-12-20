// Optional design filters, shared by "Find RTL" and the job form. The rules live in ONE place
// (rtl-acquire's acquire_filters.py, which the server loads); this panel only collects the values
// and says, for each, WHEN it is checked -- that is what tells a user how much work a filter saves.
import { RotateCcw } from "lucide-react";
import { t } from "../lib/i18n";

export type MacroMode = "any" | "none" | "required";
export type TbMode = "any" | "required" | "absent";
/** Text fields while editing (so a box can be empty); `cleanFilters` makes the request object. */
export type Filters = {
  min_rtl_loc: string; max_rtl_loc: string; min_cells: string; max_cells: string;
  macros: MacroMode; min_macros: string; max_macros: string; min_macro_types: string; gds: boolean; testbench: TbMode;
};
export const NO_FILTERS: Filters = { min_rtl_loc: "", max_rtl_loc: "", min_cells: "", max_cells: "",
  macros: "any", min_macros: "", max_macros: "", min_macro_types: "", gds: false, testbench: "any" };

const NUM_KEYS = ["min_rtl_loc", "max_rtl_loc", "min_cells", "max_cells", "min_macros", "max_macros", "min_macro_types"] as const;
const num = (s: string) => (s.trim() === "" ? undefined : Number(s));

/** The first thing wrong with the values, in the user's language, or "". */
export function filterError(f: Filters): string {
  for (const k of NUM_KEYS) {
    const v = f[k].trim();
    if (v !== "" && !/^\d+$/.test(v)) return t("请填写不小于 0 的整数");
  }
  const pairs: [string, string, string][] = [[f.min_rtl_loc, f.max_rtl_loc, "RTL 行数"], [f.min_cells, f.max_cells, "综合后单元数"]];
  if (f.macros === "required") pairs.push([f.min_macros, f.max_macros, "硬宏数量"]);
  for (const [lo, hi, label] of pairs) {
    if (lo.trim() !== "" && hi.trim() !== "" && Number(lo) > Number(hi)) return t("{label}：最小值不能大于最大值", { label: t(label) });
  }
  if (f.macros === "required" && f.max_macros.trim() === "0") return t("「含硬宏」时数量上限不能是 0");
  if (f.macros === "required" && (num(f.min_macro_types) === 0 ||
      (num(f.min_macro_types) ?? 1) > (num(f.max_macros) ?? Infinity))) return t("种类数应大于零且不超过实例上限");
  return "";
}

/** The request object: only what the user set; undefined when nothing is. */
export function cleanFilters(f: Filters): Record<string, any> | undefined {
  const out: Record<string, any> = {};
  for (const k of ["min_rtl_loc", "max_rtl_loc", "min_cells", "max_cells"] as const) {
    const v = num(f[k]); if (v !== undefined) out[k] = v;
  }
  if (f.macros !== "any") out.macros = f.macros;
  if (f.macros === "required") {
    const lo = num(f.min_macros), hi = num(f.max_macros);
    if (lo !== undefined && lo > 1) out.min_macros = lo;
    if (hi !== undefined) out.max_macros = hi;
    if (num(f.min_macro_types)) out.min_macro_types = num(f.min_macro_types);
    if (f.gds) out.macro_layout = "gds";
  }
  if (f.testbench !== "any") out.testbench = f.testbench;
  return Object.keys(out).length ? out : undefined;
}

export const fmtInt = (n: number) => n.toLocaleString("en-US");
/** Two significant digits: an estimate should not look more exact than it is. */
export const fmtCompact = (n: number) => {
  if (!isFinite(n) || n <= 0) return "0";
  const mag = Math.pow(10, Math.max(0, Math.floor(Math.log10(n)) - 1));
  return fmtInt(Math.round(n / mag) * mag);
};
/** "≥1,000" / "≤50" / "1,000–20,000" */
export function rangeText(lo?: number, hi?: number): string {
  if (lo !== undefined && hi !== undefined) return `${fmtInt(lo)}–${fmtInt(hi)}`;
  return lo !== undefined ? `≥${fmtInt(lo)}` : hi !== undefined ? `≤${fmtInt(hi)}` : "";
}

/** Short chips describing a request object ("1,000–20,000 cells", "no hard macros", ...). */
export function filterChips(c?: Record<string, any> | null): string[] {
  if (!c) return [];
  const chips: string[] = [];
  if (c.min_rtl_loc !== undefined || c.max_rtl_loc !== undefined) chips.push(t("RTL {r} 行", { r: rangeText(c.min_rtl_loc, c.max_rtl_loc) }));
  if (c.min_cells !== undefined || c.max_cells !== undefined) chips.push(t("{r} 个单元", { r: rangeText(c.min_cells, c.max_cells) }));
  if (c.macros === "none") chips.push(t("不含硬宏"));
  else if (c.macros === "required") {
    const r = rangeText(c.min_macros && c.min_macros > 1 ? c.min_macros : undefined, c.max_macros);
    chips.push(r ? t("硬宏 {r} 个", { r }) : t("含硬宏"));
  }
  if (c.min_macro_types) chips.push(t("至少 {n} 种硬宏", { n: c.min_macro_types }));
  if (c.macro_layout === "gds") chips.push(t("真实 GDS"));
  if (c.testbench === "required") chips.push(t("带测试平台"));
  else if (c.testbench === "absent") chips.push(t("不带测试平台"));
  return chips;
}

// post-synthesis cells, the size measure users know from the result pages
const SIZES: { id: string; label: string; lo: string; hi: string }[] = [
  { id: "s", label: "小 · 1 千以下", lo: "", hi: "1000" },
  { id: "m", label: "中 · 1 千–2 万", lo: "1000", hi: "20000" },
  { id: "l", label: "大 · 2 万–10 万", lo: "20000", hi: "100000" },
  { id: "xl", label: "超大 · 10 万以上", lo: "100000", hi: "" },
];

function Seg<T extends string>({ value, options, onChange, label }: { value: T; options: [T, string][]; onChange: (v: T) => void; label: string }) {
  return (
    <div className="inline-flex flex-wrap rounded-xl bg-panel2 p-1 text-sm" role="group" aria-label={label}>
      {options.map(([k, l]) => (
        <button key={k} type="button" aria-pressed={value === k} onClick={() => onChange(k)}
          className={`rounded-lg px-3 py-1.5 ${value === k ? "bg-panel font-medium text-fg shadow-card" : "text-muted hover:text-fg"}`}>{t(l)}</button>))}
    </div>);
}

function Range({ lo, hi, onLo, onHi, label, unit }: { lo: string; hi: string; onLo: (v: string) => void; onHi: (v: string) => void; label: string; unit: string }) {
  const bad = (v: string) => v.trim() !== "" && !/^\d+$/.test(v.trim());
  const cls = (v: string) => `input w-28 text-right tabular-nums ${bad(v) ? "border-bad" : ""}`;
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm">
      <input className={cls(lo)} inputMode="numeric" placeholder={t("不限")} value={lo} aria-label={t("{label}最小值", { label })}
        onChange={(e) => onLo(e.target.value)} />
      <span className="text-faint">–</span>
      <input className={cls(hi)} inputMode="numeric" placeholder={t("不限")} value={hi} aria-label={t("{label}最大值", { label })}
        onChange={(e) => onHi(e.target.value)} />
      <span className="text-muted">{unit}</span>
    </div>);
}

function Row({ title, when, children }: { title: string; when: string; children: any }) {
  return (
    <div className="grid gap-2 py-3.5 first:pt-0 last:pb-0 sm:grid-cols-[8.5rem_1fr]">
      <div className="pt-1.5 text-sm font-medium">{title}</div>
      <div className="min-w-0">
        {children}
        <p className="mt-1.5 text-xs leading-5 text-muted">{when}</p>
      </div>
    </div>);
}

/** `mode="find"`: hints describe the search (what is ruled out before a download).
 *  `mode="job"`: hints describe a job (what stops before synthesis / before place-and-route). */
export default function FilterPanel({ value, onChange, mode }: { value: Filters; onChange: (f: Filters) => void; mode: "find" | "job" }) {
  const set = (patch: Partial<Filters>) => onChange({ ...value, ...patch });
  const size = SIZES.find((s) => s.lo === value.min_cells.trim() && s.hi === value.max_cells.trim())?.id
    ?? (value.min_cells.trim() || value.max_cells.trim() ? "custom" : "any");
  const active = !!cleanFilters(value);
  const err = filterError(value);
  const find = mode === "find";
  return (
    <div>
      <div className="divide-y divide-line">
        <Row title={t("电路规模")} when={find
          ? t("综合后才有精确的单元数。搜索时先按 RTL 行数预估并把最接近的排在前面；提交任务后，不在范围内的设计会在布局布线前停止。")
          : t("综合后立即检查：不在范围内的设计在布局布线前停止，不占用后面的算力。")}>
          <div className="flex flex-wrap gap-1.5">
            <button type="button" aria-pressed={size === "any"} onClick={() => set({ min_cells: "", max_cells: "" })}
              className={`chip border py-1 ${size === "any" ? "border-accent bg-accent/10 text-accent" : "border-line text-muted hover:text-fg"}`}>{t("不限")}</button>
            {SIZES.map((s) => (
              <button key={s.id} type="button" aria-pressed={size === s.id} onClick={() => set({ min_cells: s.lo, max_cells: s.hi })}
                className={`chip border py-1 ${size === s.id ? "border-accent bg-accent/10 text-accent" : "border-line text-muted hover:text-fg"}`}>{t(s.label)}</button>))}
          </div>
          <div className="mt-2.5">
            <Range lo={value.min_cells} hi={value.max_cells} onLo={(v) => set({ min_cells: v })} onHi={(v) => set({ max_cells: v })}
              label={t("综合后单元数")} unit={t("个单元（综合后）")} />
          </div>
        </Row>
        <Row title={t("RTL 行数")} when={find
          ? t("不含注释和空行。搜索时不用下载就能排除装不下这么多行的仓库；下载后按每个设计精确统计。")
          : t("不含注释和空行，综合前检查：不符合的设计不会开始综合。")}>
          <Range lo={value.min_rtl_loc} hi={value.max_rtl_loc} onLo={(v) => set({ min_rtl_loc: v })} onHi={(v) => set({ max_rtl_loc: v })}
            label={t("RTL 行数")} unit={t("行")} />
        </Row>
        <Row title={t("硬宏")} when={find
          ? t("按综合后网表里硬宏实例（如 SRAM 宏）的个数计。没有例化任何平台硬宏的设计，不用综合就能确定是 0 个。")
          : t("按综合后网表里硬宏实例（如 SRAM 宏）的个数计，在布局布线前检查。")}>
          <Seg label={t("硬宏")} value={value.macros} onChange={(v) => set({ macros: v, ...(v === "required" ? {} : { min_macros: "", max_macros: "", min_macro_types: "", gds: false }) })}
            options={[["any", "不限"], ["none", "不含硬宏"], ["required", "含硬宏"]]} />
          {value.macros === "required" && (
            <div className="mt-2.5">
              <Range lo={value.min_macros} hi={value.max_macros} onLo={(v) => set({ min_macros: v })} onHi={(v) => set({ max_macros: v })}
                label={t("硬宏数量")} unit={t("个硬宏实例")} />
              <div className="mt-3 flex flex-wrap items-center gap-4 text-sm">
                <label className="flex items-center gap-2">{t("最少种类")}
                  <input className="input w-24" inputMode="numeric" placeholder="1" value={value.min_macro_types}
                    onChange={(e) => set({ min_macro_types: e.target.value })} />
                </label>
                <label className="flex items-center gap-2">
                  <input type="checkbox" checked={value.gds} onChange={(e) => set({ gds: e.target.checked })} />
                  {t("每种硬宏都要有真实 GDS")}
                </label>
              </div>
            </div>)}
        </Row>
        <Row title={t("测试平台")} when={find
          ? t("按所选顶层核对仿真文件或 cocotb 配置。文件名只用于排序，未执行仿真。")
          : t("指源码目录或仓库里有直接驱动该设计的测试平台，综合前检查。")}>
          <Seg label={t("测试平台")} value={value.testbench} onChange={(v) => set({ testbench: v })}
            options={[["any", "不限"], ["required", "必须有"], ["absent", "不能有"]]} />
        </Row>
      </div>
      {(err || active) && (
        <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-line pt-3">
          {err ? <span role="alert" className="text-sm text-bad">{err}</span>
            : filterChips(cleanFilters(value)).map((c) => <span key={c} className="chip bg-accent/10 text-accent">{c}</span>)}
          <button type="button" className="ml-auto flex items-center gap-1 text-xs text-muted hover:text-fg" onClick={() => onChange(NO_FILTERS)}>
            <RotateCcw size={12} /> {t("清除全部条件")}</button>
        </div>)}
    </div>
  );
}
