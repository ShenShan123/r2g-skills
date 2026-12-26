// Find RTL: a targeted search, not a list to wade through. The filters act as early as each can --
// in the query, on a repository's file listing (nothing downloaded), on the source after download,
// and on the netlist after synthesis -- and the page shows at which of those each answer was given.
import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Search, Loader2, Star, Download, ChevronDown, ChevronRight, Ban, CheckCircle2, CircleHelp, ExternalLink, Play, SlidersHorizontal, Scale } from "lucide-react";
import { api, Fetched, FetchSummary, FilterReason, FoundDesign, Output, OUTPUT_LABEL, Platform, PlatformInfo, PLATFORM_LABEL, RepoHit, RtlDownload, RtlSearch } from "../lib/api";
import RtlDownloads from "../components/RtlDownloads";
import FilterPanel, { cleanFilters, filterChips, filterError, Filters, fmtCompact, fmtInt, NO_FILTERS, rangeText } from "../components/FilterPanel";
import { t, tb, useLang } from "../lib/i18n";

const CHECK_BATCH = 3;
const canonical = (url: string) => url.replace(/(\.git)?\/?$/, "");
const IDEAS = ["uart", "risc-v", "fifo", "aes", "spi", "i2c", "fft", "ethernet mac"];
type FetchState = { loading: boolean; data?: Fetched; error?: string; open: boolean };
const rowKey = (d: FoundDesign) => JSON.stringify([d.path, d.top_candidates[0]]);
type Pick = { repo: string; design: FoundDesign; top: string };

/** Why the file listing ruled a repository out, in the user's language (the raw reason is the tooltip). */
function skipReason(r: RepoHit): string {
  const raw = r.screen_reason ?? "";
  const parts: string[] = [];
  if (/(^|; )rtl:/.test(raw)) parts.push(t("仓库里没有 HDL 设计文件"));
  if (/(^|; )rtl_loc:/.test(raw)) {
    parts.push(/smallest/.test(raw) ? t("最小的 HDL 文件也超过了行数上限")
      : t("全部 HDL 合计约 {n} 行，达不到要求的规模", { n: fmtInt(r.est_rtl_loc ?? 0) }));
  }
  if (/(^|; )testbench:/.test(raw)) parts.push(t("仓库里没有任何测试平台文件"));
  return parts.join(t("；")) || raw;
}

/** A pasted repository address ("https://github.com/o/r", "github.com/o/r", "o/r") instead of keywords. */
function repoUrl(q: string): string | null {
  const m = q.trim().match(/^(?:https?:\/\/)?(github\.com|gitlab\.com|gitee\.com)\/([\w.-]+)\/([\w.-]+?)(?:\.git)?\/?$/)
    ?? q.trim().match(/^()([\w.-]+)\/([\w.-]+)$/);
  return m ? `https://${m[1] || "github.com"}/${m[2]}/${m[3]}` : null;
}

const TONE: Record<string, string> = { pass: "bg-ok/12 text-ok", reject: "bg-bad/12 text-bad", unknown: "bg-panel2 text-muted" };

/** One measured value of a design, coloured by what the matching filter said about it. */
function Metric({ text, verdict, title }: { text: string; verdict?: string; title?: string }) {
  return <span title={title} className={`chip ${TONE[verdict ?? "unknown"] ?? TONE.unknown}`}>{text}</span>;
}

const CRITERION: Record<string, string> = { rtl_loc: "RTL 行数", cells: "电路规模", macros: "硬宏", testbench: "测试平台" };
const criterion = (c: string) => t(CRITERION[c] ?? c);

/** Where all the designs of a repository went, and which filter to relax when none is left. */
function Totals({ s }: { s: FetchSummary }) {
  const by = Object.entries(s.rejected_by).sort((a, b) => b[1] - a[1]).map(([c, n]) => `${criterion(c)} ${fmtInt(n)}`).join(t("，"));
  const parts = [t("{n} 个可用", { n: fmtInt(s.selectable) })];
  if (s.rejected) parts.push(t("{n} 个被筛选条件排除（{by}）", { n: fmtInt(s.rejected), by }));
  if (s.incomplete) {
    parts.push(s.fpga_only ? t("{n} 个缺少模块定义（其中 {f} 个仅限 FPGA）", { n: fmtInt(s.incomplete), f: fmtInt(s.fpga_only) })
      : t("{n} 个缺少模块定义", { n: fmtInt(s.incomplete) }));
  }
  if (s.unverified) parts.push(t("{n} 个证据不足", { n: fmtInt(s.unverified) }));
  return (
    <div className="space-y-1 px-4 pb-3 text-sm">
      <p>{t("共 {n} 个设计：", { n: fmtInt(s.total) })}{parts.join(t("，"))}{t("。")}
        {s.selectable > s.shown && <span className="text-muted">{t("下面只列出前 {n} 个。", { n: s.shown })}</span>}</p>
      {!s.selectable && s.relax.length > 0 && (
        <p className="text-warn">{t("放宽一个条件就有可用的设计：")}
          {s.relax.map((r) => t("去掉「{c}」条件，有 {n} 个", { c: criterion(r.criterion), n: fmtInt(r.designs) })).join(t("；"))}{t("。")}</p>)}
      {!s.selectable && !s.relax.length && s.complete > 0 && (
        <p className="text-warn">{t("只放宽一个条件还不够，需要同时放宽多个条件。")}</p>)}
    </div>);
}

function DesignRow({ d, repo, picked, onPick, onTop }: { d: FoundDesign; repo: string; picked?: Pick;
  onPick: (on: boolean) => void; onTop: (top: string) => void }) {
  const why = (c: string) => d.filter_reasons.find((r: FilterReason) => r.criterion === c);
  const usable = d.self_contained && d.top_candidates.length > 0;
  const rejected = d.filter === "reject";
  const unverified = why("testbench")?.verdict === "unknown" || why("macros")?.verdict === "unknown" && d.macro_refs === null;
  const can = d.selectable ?? (usable && !rejected && !unverified);
  const cells = why("cells");
  const fpga = d.fpga_primitives ?? [];
  return (
    <li className={`flex gap-3 px-4 py-3 ${can ? "" : "opacity-70"}`}>
      <input type="checkbox" className="mt-1 h-4 w-4 shrink-0 accent-[rgb(var(--accent))]" disabled={!can} checked={!!picked}
        aria-label={t("选择设计 {name}", { name: d.rel + " · " + d.top_candidates[0] })} onChange={(e) => onPick(e.target.checked)} />
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span className="truncate font-mono text-sm font-medium">{d.rel}</span>
          {d.filter === "pass" && <span className="chip bg-ok/15 text-ok"><CheckCircle2 size={12} />{t("符合条件")}</span>}
          {unverified && <span className="chip bg-warn/15 text-warn">{t("证据不足")}</span>}
          {fpga.length > 0 && <span className="chip bg-warn/15 text-warn" title={t("用到 FPGA 厂商的专用单元，ASIC 平台上没有：{names}", { names: fpga.join(", ") })}><Ban size={12} />{t("仅限 FPGA")}</span>}
          {d.filter === "unknown" && !unverified && !fpga.length && <span className="chip bg-warn/15 text-warn" title={t("源码能确定的条件都符合；单元数、硬宏数量要综合后才精确")}><CircleHelp size={12} />{t("综合后确定")}</span>}
          {rejected && <span className="chip bg-bad/15 text-bad"><Ban size={12} />{t("不符合条件")}</span>}
        </div>
        <div className="mt-1.5 flex flex-wrap gap-1.5">
          <Metric text={t("RTL {n} 行", { n: fmtInt(d.rtl_loc) })} verdict={why("rtl_loc")?.verdict} title={t("{n} 个源文件", { n: d.files })} />
          <Metric verdict={why("testbench")?.verdict} title={d.testbench_files.join("\n") || undefined}
            text={d.has_testbench === true ? t("有测试平台") : d.has_testbench === false ? t("无测试平台") : t("测试平台未知")} />
          <Metric verdict={why("macros")?.verdict} title={t("硬宏数量以综合后网表为准")}
            text={d.macro_refs === null ? t("无可绑定的平台硬宏") : d.platform_macros.length ? t("例化硬宏 {names}", { names: d.platform_macros.join(", ") }) : t("未例化硬宏")} />
          {!!d.platform_macros.length && d.macro_layouts && (
            <Metric text={t("带 GDS 的种类 {n}/{total}", { n: d.macro_layouts.length, total: d.platform_macros.length })} />)}
          <Metric verdict={cells?.verdict === "reject" ? "reject" : undefined}
            title={t("只按 RTL 行数估算，误差常达数倍：实测设计中有一半落在 {lo}–{hi} 个单元。综合后才有精确值。", {
              lo: fmtInt((d.predicted_cells_likely ?? d.predicted_cells_range)[0]),
              hi: fmtInt((d.predicted_cells_likely ?? d.predicted_cells_range)[1]) })}
            text={d.predicted_cells_likely
              ? t("粗估 {lo}–{hi} 个单元", { lo: fmtCompact(d.predicted_cells_likely[0]), hi: fmtCompact(d.predicted_cells_likely[1]) })
              : t("预计约 {n} 个单元", { n: fmtInt(d.predicted_cells) })} />
        </div>
        {!d.self_contained && (
          <p className="mt-1.5 text-xs text-warn">{t("缺少模块定义，不能直接提交：")}<span className="font-mono">{d.missing_modules.join(", ")}</span></p>)}
        {usable && d.top_candidates.length > 1 && (
          <label className="mt-2 flex items-center gap-2 text-xs text-muted">
            {t("顶层模块")}
            <select className="input w-auto py-1 font-mono text-xs" value={picked?.top ?? d.top_candidates[0]} disabled={!can}
              onChange={(e) => onTop(e.target.value)}>
              {d.top_candidates.map((m) => <option key={m} value={m}>{m}</option>)}
            </select>
          </label>)}
        {usable && d.top_candidates.length === 1 && (
          <p className="mt-1.5 text-xs text-muted">{t("顶层模块")} <span className="font-mono">{d.top_candidates[0]}</span></p>)}
      </div>
    </li>);
}

function RepoCard({ r, state, picks, onFetch, onToggle, onPick, onTop }: { r: RepoHit; state?: FetchState; picks: Map<string, Pick>;
  onFetch: () => void; onToggle: () => void; onPick: (d: FoundDesign, on: boolean) => void; onTop: (d: FoundDesign, top: string) => void }) {
  const lang = useLang();
  const pushed = r.last_push ? new Date(r.last_push).toLocaleDateString(lang === "en" ? "en-US" : "zh-CN", { year: "numeric", month: "short" }) : "";
  const data = state?.data;
  return (
    <div className={`card overflow-hidden ${r.skip ? "opacity-65" : ""}`}>
      <div className="flex flex-wrap items-start gap-3 p-4">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <a href={r.url} target="_blank" rel="noreferrer" className="inline-flex min-w-0 items-center gap-1 font-semibold hover:text-accent">
              <span className="truncate">{r.repo}</span><ExternalLink size={13} className="shrink-0 text-faint" /></a>
            <span className="inline-flex items-center gap-1 text-xs text-muted"><Star size={12} />{fmtInt(r.stars)}</span>
            {r.license && r.license !== "NOASSERTION" && <span className="inline-flex items-center gap-1 text-xs text-muted"><Scale size={12} />{r.license}</span>}
            {pushed && <span className="text-xs text-faint">{t("更新于 {d}", { d: pushed })}</span>}
          </div>
          {r.description && <p className="mt-1 line-clamp-2 text-sm text-muted">{r.description}</p>}
          {!data && <div className="mt-2 flex flex-wrap gap-1.5">
            {r.est_rtl_loc != null && r.hdl_files != null && (
              <span className="chip bg-panel2 text-muted" title={t("按文件大小估算，未下载")}>{t("约 {n} 行 RTL · {f} 个文件", { n: fmtInt(r.est_rtl_loc), f: r.hdl_files })}</span>)}
            {r.testbench_files != null && (
              <span className="chip bg-panel2 text-muted">{r.testbench_files ? t("{n} 个测试文件", { n: r.testbench_files }) : t("文件名未提示测试平台")}</span>)}
            {r.macro_evidence && <span className="chip bg-accent2/12 text-accent2" title={t("README 或简介里提到了这个平台的硬宏，最可能含有硬宏设计")}>{t("提到 {m}", { m: r.macro_evidence })}</span>}
            {r.macro_hints.length > 0 && <span className="chip bg-panel2 text-muted" title={r.macro_hints.join(", ")}>{t("含宏相关文件")}</span>}
            {r.screen === "not_checked" && <span className="chip bg-panel2 text-faint" title={r.screen_reason ?? undefined}>{t("未预筛")}</span>}
          </div>}
          {!data && r.skip && (
            <p className="mt-2 flex items-start gap-1.5 text-sm text-muted" title={r.screen_reason ?? undefined}>
              <Ban size={14} className="mt-0.5 shrink-0" /><span>{t("没有下载，已排除：")}{skipReason(r)}</span></p>)}
        </div>
        {!data ? (
          <button className={r.skip ? "btn-ghost" : "btn-primary"} disabled={state?.loading} onClick={onFetch}>
            {state?.loading ? <Loader2 size={15} className="animate-spin" /> : <Download size={15} />}
            {state?.loading ? t("下载并分析中…") : r.skip ? t("仍要查看") : t("查看设计")}
          </button>
        ) : (
          <button className="btn-ghost" onClick={onToggle} aria-expanded={state?.open}>
            {state?.open ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
            {t("{m}/{n} 个设计可用", {
              m: data.summary?.selectable ?? data.designs.filter((d) => d.selectable ?? (d.self_contained && d.filter !== "reject")).length,
              n: data.summary?.total ?? data.designs.length })}
          </button>)}
      </div>
      {state?.error && <p role="alert" className="border-t border-line px-4 py-3 text-sm text-bad">{tb(state.error)}</p>}
      {data && state?.open && (
        <div className="border-t border-line bg-panel2/40">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-2 text-xs text-muted">
            <span>{t("许可证：{l}", { l: tb(data.license) })}</span>
            <span>{t("使用前请自行确认许可证是否适用")}</span>
          </div>
          {data.summary && data.summary.total > 0 && <Totals s={data.summary} />}
          {data.designs.length === 0 ? <p className="px-4 pb-4 text-sm text-muted">{t("这个仓库没有满足当前条件的可用设计")}</p> : (
            <ul className="divide-y divide-line border-t border-line bg-panel">
              {data.designs.map((d) => (
                <DesignRow key={rowKey(d)} d={d} repo={r.repo} picked={picks.get(rowKey(d))}
                  onPick={(on) => onPick(d, on)} onTop={(top) => onTop(d, top)} />))}
            </ul>)}
        </div>)}
    </div>);
}

export default function Find() {
  const nav = useNavigate();
  useLang();
  const [keyword, setKeyword] = useState("");
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [showFilters, setShowFilters] = useState(true);
  const [onlyUsable, setOnlyUsable] = useState(true);
  const [checking, setChecking] = useState("");
  const [stopping, setStopping] = useState(false);
  const [revision, setRevision] = useState(0);
  const scanning = useRef(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [result, setResult] = useState<(RtlSearch & { keyword: string; sent: string }) | null>(null);
  const [fetched, setFetched] = useState<Record<string, FetchState>>({});
  const [picks, setPicks] = useState<Map<string, Pick>>(new Map());
  const [platforms, setPlatforms] = useState<PlatformInfo[]>(
    Object.entries(PLATFORM_LABEL).filter(([id]) => id !== "asap7").map(([id, label]) => ({ id, label })));
  const [platform, setPlatform] = useState<Platform>("nangate45");
  const [output, setOutput] = useState<Output>("graph");
  const [starting, setStarting] = useState(false);
  const [startErr, setStartErr] = useState("");
  const [collect, setCollect] = useState(false);
  const [target, setTarget] = useState("1");
  const [limit, setLimit] = useState("5");
  const [minutes, setMinutes] = useState("");
  const [history, setHistory] = useState(true);
  const [reserve, setReserve] = useState(false);
  const abort = useRef<AbortController | null>(null);

  useEffect(() => { api.platforms().then((r) => r.platforms.length && setPlatforms(r.platforms)).catch(() => {}); }, []);
  useEffect(() => () => abort.current?.abort(), []);

  const ferr = filterError(filters);
  const clean = ferr ? undefined : cleanFilters(filters);
  const sent = JSON.stringify({ filters, platform, onlyUsable });
  // Stop scheduling when criteria change. A check already running can finish
  // under its original criteria, but cannot populate a new search.
  const criteria = useRef(sent);
  useEffect(() => {
    criteria.current = sent;
    scanning.current = false;
  }, [sent]);
  const stale = !!result && (!!ferr || result.sent !== sent);
  const chips = filterChips(clean);

  function unsupportedCatalog(catalog: RtlSearch["catalog"]) {
    return !!catalog && (clean?.macros === "required" && !catalog.masters ||
      clean?.macro_layout === "gds" && !catalog.layouts || (clean?.min_macro_types ?? 0) >
        (clean?.macro_layout === "gds" ? catalog.layouts : catalog.masters));
  }

  async function search(kw = keyword) {
    const q = kw.trim();
    if (busy || ferr || starting) return;
    abort.current?.abort();
    const ac = new AbortController(); abort.current = ac;
    scanning.current = false;
    setChecking(""); setStopping(false); setResult(null); setPicks(new Map()); setFetched({});
    setBusy(true); setErr(""); setKeyword(q); setReserve(false); setStartErr("");
    const direct = repoUrl(q);
    if (direct) {
      // a repository address: no search, straight to its designs
      const repo = direct.split("/").slice(-2).join("/");
      const hit: RepoHit = { repo, url: direct, description: "", stars: 0, last_push: "", size_kb: null, license: null,
        est_rtl_loc: null, hdl_files: null, testbench_files: null, macro_hints: [], screen: null, screen_reason: null, fit: null, skip: false };
      setResult({ repos: [hit], filters: clean ?? {}, skipped_without_download: 0, screened: 0, keyword: q, sent });
      setBusy(false);
      if (onlyUsable) void checkBatch([hit], ac);
      else void fetchRepo(hit, ac);
      return;
    }
    try {
      const r = await api.rtlSearch(q, clean, 12, ac.signal, platform);
      if (ac.signal.aborted) return;
      setResult({ ...r, keyword: q, sent });
      if (onlyUsable && criteria.current === sent && !unsupportedCatalog(r.catalog)) void checkBatch(r.repos.filter((row) => !row.skip), ac);
    } catch (e: any) {
      if (e?.name !== "AbortError") setErr(tb(e.message));
    } finally { if (abort.current === ac) setBusy(false); }
  }

  async function checkBatch(rows: RepoHit[], ac = abort.current) {
    if (!ac || ac.signal.aborted || scanning.current) return;
    scanning.current = true;
    setStopping(false);
    try {
      for (const row of rows.slice(0, CHECK_BATCH)) {
        if (ac.signal.aborted || !scanning.current) break;
        setChecking(row.repo);
        await fetchRepo(row, ac);
      }
    } finally {
      if (ac === abort.current) { scanning.current = false; setChecking(""); setStopping(false); }
    }
  }

  async function fetchRepo(r: RepoHit, searchId = abort.current) {
    setFetched((m) => ({ ...m, [r.url]: { loading: true, open: true } }));
    try {
      const data = await api.rtlFetch(r.url, clean, platform, true, searchId?.signal);
      if (searchId !== abort.current || searchId?.signal.aborted) return;
      if (data.local_path) setRevision((v) => v + 1);
      data.designs = data.designs.filter((d) => d.selectable === true);
      setFetched((m) => ({ ...m, [r.url]: { loading: false, data, open: true } }));
    } catch (e: any) {
      if (searchId !== abort.current || searchId?.signal.aborted) return;
      setFetched((m) => ({ ...m, [r.url]: { loading: false, error: e.message, open: false } }));
    }
  }

  function deleted(row: RtlDownload) {
    const matches = (url: string) => canonical(url) === canonical(row.url);
    setPicks((old) => new Map([...old].filter(([, pick]) => canonical(pick.repo) !== row.repo)));
    setFetched((old) => Object.fromEntries(Object.entries(old).filter(([url]) => !matches(url))));
    setResult((old) => old && { ...old, repos: old.repos.filter((r) => !matches(r.url)) });
    setReserve(false);
    setStartErr("");
  }

  const setPick = (repo: string, d: FoundDesign, on: boolean, top?: string) => setPicks((old) => {
    const m = new Map(old);
    if (on) m.set(rowKey(d), { repo, design: d, top: top ?? m.get(rowKey(d))?.top ?? d.top_candidates[0] });
    else m.delete(rowKey(d));
    return m;
  });

  async function start() {
    if (stale || ferr || invalid || busy || starting) return;
    setStarting(true); setStartErr("");
    try {
      const seen = new Set<string>();
      const designs = [...picks.values()].map(({ repo, design, top }) => {
        const base = `${repo.split("/").pop()}_${design.rel === "." ? top : design.rel.split("/").pop()}`.replace(/[^A-Za-z0-9_]+/g, "_");
        let name = base; for (let i = 2; seen.has(name); i++) name = `${base}_${i}`;
        seen.add(name);
        return { path: design.path, top, name };
      });
      const plan = collect ? {
        target: Number(target), max_attempts: Number(limit), history,
        minutes_per_design: minutes ? Number(minutes) : undefined, repositories: extra,
      } : undefined;
      const title = collect ? t("采集 {n} 个有效设计", { n: Number(target) }) : t("已选 {n} 个设计", { n: designs.length });
      const r = await api.createJob(designs, (result?.keyword || t("自动搜索")) + " · " + title, output, undefined, platform, clean, plan);
      nav(`/jobs/${r.job_id}`);
    } catch (e: any) { setStartErr(tb(e.message)); } finally { setStarting(false); }
  }

  const repos = result?.repos ?? [];
  const kept = useMemo(() => repos.filter((r) => !r.skip), [repos]);
  const skipped = useMemo(() => repos.filter((r) => r.skip), [repos]);
  const [showSkipped, setShowSkipped] = useState(false);
  const exactLater = !!clean && (clean.min_cells !== undefined || clean.max_cells !== undefined || clean.macros !== undefined);
  const available = kept.filter((r) => !fetched[r.url]);
  const shown = onlyUsable ? kept.filter((r) => fetched[r.url]?.data?.designs.length) : kept;
  const errors = kept.filter((r) => fetched[r.url]?.error);
  const examined = kept.filter((r) => fetched[r.url]?.data);
  const loading = Object.values(fetched).some((r) => r.loading);
  const extra = collect && reserve ? available.map((r) => r.url) : [];
  const catalog = result?.catalog ?? Object.values(fetched).find((r) => r.data)?.data?.catalog;
  const unsupported = !stale && unsupportedCatalog(catalog);
  const validCount = (x: string, max: number) => /^\d+$/.test(x) && Number(x) >= 1 && Number(x) <= max;
  const invalid = collect && (!validCount(target, 5000) || !validCount(limit, 5000) || Number(target) > Number(limit)
    || !!minutes && !validCount(minutes, 10080));
  const usablePlatforms = platforms.filter((p) => p.available !== false);

  const card = (r: RepoHit) => (
    <RepoCard key={r.url} r={r} state={fetched[r.url]} picks={picks} onFetch={() => fetchRepo(r)}
      onToggle={() => setFetched((m) => ({ ...m, [r.url]: { ...m[r.url], open: !m[r.url].open } }))}
      onPick={(d, on) => setPick(r.repo, d, on)} onTop={(d, top) => setPick(r.repo, d, true, top)} />);

  return (
    <div className="mx-auto max-w-5xl px-4 py-6 md:px-8 md:py-10">
      <h1 className="text-2xl font-bold tracking-tight md:text-3xl">{t("按条件找开源 RTL 设计")}</h1>
      <p className="mt-2 text-[15px] text-muted">
        {t("留空关键词即可按筛选条件查找 Verilog 和 SystemVerilog 仓库。也可以输入关键词或粘贴仓库地址。")}
      </p>

      <div className="card mt-6">
        <form className="flex flex-col gap-2 p-4 sm:flex-row md:p-5" onSubmit={(e) => { e.preventDefault(); search(); }}>
          <div className="relative min-w-0 flex-1">
            <Search size={17} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-faint" />
            <input className="input py-2.5 pl-9 text-[15px]" value={keyword} onChange={(e) => setKeyword(e.target.value)} autoFocus
              placeholder={t("关键词或仓库地址（可选）")} aria-label={t("搜索关键词")} maxLength={200} />
          </div>
          <select className="input w-auto py-2.5" value={platform} aria-label={t("工艺平台")} title={t("硬宏按所选平台识别")}
            onChange={(e) => setPlatform(e.target.value as Platform)}>
            {usablePlatforms.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
          </select>
          <button type="submit" className="btn-primary justify-center px-6 py-2.5" disabled={busy || !!ferr || starting}>
            {busy ? <Loader2 size={16} className="animate-spin" /> : <Search size={16} />}{busy ? t("搜索并预筛中…") : keyword.trim() ? t("搜索") : t("自动搜索")}
          </button>
        </form>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 pb-4 text-sm md:px-5">
          <label className="flex items-center gap-2 font-medium">
            <input type="checkbox" checked={onlyUsable} onChange={(e) => setOnlyUsable(e.target.checked)} />
            {t("只显示可用设计")}
          </label>
          <span className="text-xs text-muted">{onlyUsable
            ? t("每批依次下载并检查最多 {n} 个仓库，只保存有可选设计的新仓库。可用表示通过源码检查，尚未综合。", { n: CHECK_BATCH })
            : t("先列出候选仓库，点击查看设计时再下载。粘贴仓库地址会直接下载。")}</span>
        </div>
        {!result && !busy && (
          <div className="-mt-1 flex flex-wrap items-center gap-1.5 px-4 pb-4 text-xs text-muted md:px-5">
            {t("试试：")}{IDEAS.map((k) => (
              <button key={k} type="button" className="chip border border-line hover:border-accent hover:text-accent" onClick={() => search(k)}>{k}</button>))}
          </div>)}
        <div className="border-t border-line">
          <button type="button" className="flex w-full items-center gap-2 px-4 py-3 text-left text-sm font-medium md:px-5" aria-expanded={showFilters}
            onClick={() => setShowFilters(!showFilters)}>
            <SlidersHorizontal size={16} className="text-accent" />{t("筛选条件")}
            <span className="font-normal text-muted">{chips.length ? "" : t("（可选，不设就是全部）")}</span>
            <span className="flex min-w-0 flex-1 flex-wrap justify-end gap-1.5">
              {!showFilters && chips.map((c) => <span key={c} className="chip bg-accent/10 text-accent">{c}</span>)}
            </span>
            {showFilters ? <ChevronDown size={16} className="shrink-0 text-faint" /> : <ChevronRight size={16} className="shrink-0 text-faint" />}
          </button>
          {showFilters && <div className="px-4 pb-4 md:px-5 md:pb-5"><FilterPanel value={filters} onChange={setFilters} mode="find" /></div>}
        </div>
      </div>

      <RtlDownloads revision={revision} disabled={busy || loading || starting} onOpen={search} onDelete={deleted} />

      {err && <p role="alert" className="mt-4 rounded-xl bg-bad/10 px-4 py-3 text-sm text-bad">{err}</p>}

      {busy && (
        <div className="mt-6 flex items-center gap-3 text-sm text-muted"><Loader2 size={16} className="animate-spin text-accent" />
          {clean?.macros === "required" ? t("正在搜索提到该平台硬宏的仓库，并按文件清单预筛（不下载）…")
            : clean ? t("正在搜索，并按文件清单预筛仓库（不下载）…") : t("正在搜索…")}</div>)}

      {result && !busy && (
        <section className="mt-6" aria-live="polite">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
            <span className="font-medium">{result.keyword
              ? t("“{k}”：{n} 个候选仓库", { k: result.keyword, n: repos.length })
              : t("自动搜索找到 {n} 个候选仓库", { n: repos.length })}</span>
            {result.screened > 0 && (
              <span className="text-muted">{t("预筛了 {s} 个，其中 {x} 个不用下载就排除了", { s: result.screened, x: result.skipped_without_download })}</span>)}
            {stale && <button className="text-accent hover:underline" onClick={() => search(result.keyword)}>{t("条件已修改，重新搜索")}</button>}
          </div>
          {repos.length === 0 && <p className="mt-6 text-sm text-muted">{t("没有找到仓库，换个关键词，或放宽筛选条件。")}</p>}
          {!stale && repos.some((r) => r.partial_search) &&
            <p className="mt-2 text-sm text-warn">{t("部分 GitHub 查询失败，仅显示已返回的候选仓库。")}</p>}
          {!onlyUsable && !stale && repos.some((r) => r.screen === "not_checked" && r.screen_reason?.startsWith("listing budget spent")) &&
            <p className="mt-2 text-sm text-warn">{t("GitHub 文件清单请求已达限额。标为“未预筛”的仓库还需核实，请稍后重试。")}</p>}
          {!stale && catalog && clean?.macros && <p className="mt-2 text-sm text-muted">
            {t("平台提供 {n} 种硬宏，其中 {g} 种带 GDS", { n: catalog.masters, g: catalog.layouts })}</p>}
          {unsupported && <p role="alert" className="mt-2 text-sm text-warn">{t("当前工艺库无法满足硬宏条件，请切换平台或调整筛选条件。")}</p>}
          {onlyUsable && !stale && !unsupported && repos.length > 0 &&
            <div className="mt-3 space-y-2 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <span>{t("已检查 {n} 个仓库，找到 {m} 个可选设计", { n: examined.length,
                  m: shown.reduce((n, r) => {
                    const data = fetched[r.url].data;
                    return n + (data?.summary?.selectable ?? data?.designs.length ?? 0);
                  }, 0) })}</span>
                {checking ? <>
                  <Loader2 size={14} className="animate-spin text-accent" />
                  <span className="break-all text-muted">{checking}</span>
                  <button className="btn-ghost" disabled={stopping} onClick={() => { scanning.current = false; setStopping(true); }}>
                    {stopping ? t("正在完成当前检查…") : t("检查完当前仓库后停止")}</button>
                </> : available.length > 0 &&
                  <button className="btn-ghost" onClick={() => checkBatch(available)}>
                    {t("继续检查（剩余 {n} 个仓库）", { n: available.length })}</button>}
              </div>
              {errors.length > 0 && <div role="alert" className="break-words text-warn">
                <details className="inline-block max-w-full align-middle">
                  <summary className="cursor-pointer">{t("{n} 个仓库检查失败", { n: errors.length })}</summary>
                  {errors.map((r) => <p key={r.url} className="mt-1 break-all">{r.repo} · {tb(fetched[r.url].error ?? "")}</p>)}
                </details>
                {!checking && <button className="btn-ghost" onClick={() => checkBatch(errors)}>{t("重试检查")}</button>}
              </div>}
              {!checking && !shown.length && (!errors.length || examined.length > 0) &&
                <p className="text-muted">{t("本批未找到可用设计。可以继续检查其他仓库或放宽筛选条件。")}</p>}
            </div>}
          {!stale && !unsupported && !!shown.length && (
            <div className="card mt-4 p-4">
              <label className="flex items-center gap-2 text-sm font-medium">
                <input type="checkbox" checked={collect} onChange={(e) => setCollect(e.target.checked)} />
                {t("按通过数量自动补充")}
              </label>
              {collect && <div className="mt-3 space-y-3 text-sm">
                <p className="text-xs text-muted">{t("只计入签核和数据集校验均通过的设计。优先尝试已选项，失败或筛除后自动补位。")}</p>
                <div className="grid gap-3 sm:grid-cols-3">
                  <label>{t("通过目标")}<input inputMode="numeric" className="input mt-1 w-full" value={target} onChange={(e) => setTarget(e.target.value)} /></label>
                  <label>{t("最多尝试设计数")}<input inputMode="numeric" className="input mt-1 w-full" value={limit} onChange={(e) => setLimit(e.target.value)} /></label>
                  <label>{t("每个设计限时（分钟）")}<input inputMode="numeric" placeholder={t("不限")} className="input mt-1 w-full" value={minutes} onChange={(e) => setMinutes(e.target.value)} /></label>
                </div>
                <label className="flex items-center gap-2"><input type="checkbox" checked={history} onChange={(e) => setHistory(e.target.checked)} />
                  {t("参考本机同类设计的耗时和通过率排序")}</label>
                {available.length > 0 && <label className="flex items-start gap-2"><input type="checkbox" className="mt-1" checked={reserve} onChange={(e) => setReserve(e.target.checked)} />
                  {t("允许按需下载并处理本次结果中其余 {n} 个未展开的仓库", { n: available.length })}</label>}
                {extra.length > 0 && <p className="break-words text-xs text-muted">{available.map((r) => r.repo).join(" · ")}</p>}
                {invalid && <p role="alert" className="text-warn">{t("目标和尝试上限需为 1 到 5000 的整数，目标不能超过上限。限时可留空，最多 10080 分钟。")}</p>}
                {!invalid && !extra.length && picks.size < Number(target) && <p className="text-warn">{t("候选数量不足，候选用完即停止。")}</p>}
              </div>}
            </div>)}
          {!stale && <div className="mt-3 space-y-3">{shown.map(card)}</div>}
          {!onlyUsable && !stale && skipped.length > 0 && (
            <div className="mt-4">
              <button type="button" className="flex items-center gap-1.5 text-sm text-muted hover:text-fg" aria-expanded={showSkipped} onClick={() => setShowSkipped(!showSkipped)}>
                {showSkipped ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
                {t("{n} 个仓库已排除，没有下载（点开看原因）", { n: skipped.length })}</button>
              {showSkipped && <div className="mt-3 space-y-3">{skipped.map(card)}</div>}
            </div>)}
        </section>)}

      {(picks.size > 0 || extra.length > 0) && !stale && !busy && !unsupported && (
        <div className="sticky bottom-16 z-20 mt-6 md:bottom-4">
          <div className="card flex flex-wrap items-center gap-3 border-accent/50 p-3 shadow-lg md:p-4">
            <div className="min-w-0 flex-1">
              <div className="font-medium">{t("已选 {n} 个设计", { n: picks.size })}</div>
              <div className="text-xs text-muted">
                {exactLater ? t("单元数和硬宏数量在综合后核对：不符合的设计会在布局布线前停止。")
                  : clean ? t("会带着这些筛选条件提交。") : t("提交后自动综合、布局布线、签核并生成数据集。")}</div>
              {startErr && <div role="alert" className="mt-1 text-sm text-bad">{startErr}</div>}
            </div>
            <span className="chip bg-panel2 text-muted" title={t("在搜索框旁边更换平台")}>{PLATFORM_LABEL[platform] ?? platform}</span>
            <select className="input w-auto" value={output} aria-label={t("数据集类型")} onChange={(e) => setOutput(e.target.value as Output)}>
              {(["graph", "image"] as const).map((o) => <option key={o} value={o}>{t(OUTPUT_LABEL[o])}</option>)}
            </select>
            <button className="btn-primary px-5 py-2.5" disabled={starting || invalid || !!ferr || (!!checking && reserve && collect)} onClick={start}>
              {starting ? <Loader2 size={16} className="animate-spin" /> : <Play size={16} />}{starting ? t("提交中…") : t("开始处理")}
            </button>
          </div>
        </div>)}
    </div>
  );
}

// (kept for the tooltip of the "wanted range" column in future tables)
export const wanted = (c: Record<string, any> | undefined, lo: string, hi: string) => (c ? rangeText(c[lo], c[hi]) : "");
