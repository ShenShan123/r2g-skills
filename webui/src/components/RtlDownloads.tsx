import { useEffect, useState } from "react";
import { ChevronDown, ChevronRight, Loader2, RefreshCw, Trash2 } from "lucide-react";
import { api, RtlDownload } from "../lib/api";
import { t, tb } from "../lib/i18n";

export default function RtlDownloads({ revision, disabled, onOpen, onDelete }: {
  revision: number; disabled: boolean; onOpen: (url: string) => void; onDelete: (row: RtlDownload) => void;
}) {
  const [rows, setRows] = useState<RtlDownload[]>([]);
  const [open, setOpen] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [removing, setRemoving] = useState("");
  const [error, setError] = useState("");
  const [listError, setListError] = useState("");
  useEffect(() => {
    let active = true;
    api.rtlDownloads().then((r) => {
      if (active) { setRows(r.downloads); setListError(""); }
    }).catch((e) => { if (active) setListError(e.message); });
    return () => { active = false; };
  }, [revision, refresh]);

  async function remove(row: RtlDownload) {
    if (!window.confirm(t("删除 {repo} 的本地源码副本？已生成的数据集和任务记录会保留。", { repo: row.repo }))) return;
    setRemoving(row.id); setError("");
    try {
      await api.rtlDelete(row.id);
      setRows((old) => old.filter((d) => d.id !== row.id));
      onDelete(row);
    } catch (e: any) { setError(e.message); }
    finally { setRemoving(""); setRefresh((n) => n + 1); }
  }

  return (
    <div className="card mt-3 px-4 text-sm md:px-5">
      <div className="flex items-center justify-between">
        <button type="button" className="flex flex-1 items-center gap-2 py-3 font-medium" aria-expanded={open}
          onClick={() => { if (!open) setRefresh((n) => n + 1); setOpen(!open); }}>
          {open ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
          {t("已下载的仓库")} ({rows.length})
        </button>
        {open && <button className="btn-ghost" onClick={() => { setError(""); setRefresh((n) => n + 1); }}>
          <RefreshCw size={14} />{t("刷新")}</button>}
      </div>
      {open && <div className="pb-3">
        {(error || listError) && <p role="alert" className="break-words text-bad">{tb(error || listError)}</p>}
        {!rows.length && !listError && <p className="text-muted">{t("暂无已下载的仓库")}</p>}
        {rows.map((row) => (
          <div key={row.id} className="flex items-center gap-2 border-t border-line py-2">
            <button className="min-w-0 flex-1 truncate text-left text-accent hover:underline" title={row.url}
              disabled={disabled || !!removing} onClick={() => onOpen(row.url)}>{row.repo}</button>
            {row.in_use && <span className="text-xs text-muted">{t("使用中")}</span>}
            <button className="btn-ghost shrink-0 text-bad" aria-label={t("删除 {repo}", { repo: row.repo })}
              disabled={disabled || row.in_use || !!removing} onClick={() => remove(row)}>
              {removing === row.id ? <Loader2 size={14} className="animate-spin" /> : <Trash2 size={14} />}{t("删除")}
            </button>
          </div>))}
      </div>}
    </div>);
}
