import { Button } from "../ui";

export interface PaginationProps {
  /** 当前页码（从 1 起，与 code_learning `ui/Pagination` 同一契约）。 */
  page: number;
  pageSize: number;
  total: number;
  onChange: (page: number) => void;
  /** 无障碍名称，各列表各自区分。 */
  label?: string;
  loading?: boolean;
}

/**
 * 列表分页器：上一页 / 下一页 + 页码与总数。
 * 只有一页时返回 `null`；页码越界由组件自己夹到 [1, pageCount]。
 */
export function Pagination({
  page,
  pageSize,
  total,
  onChange,
  label = "列表分页",
  loading = false,
}: PaginationProps) {
  const pageCount = Math.max(1, Math.ceil(total / Math.max(1, pageSize)));
  if (pageCount <= 1) return null;

  const current = Math.min(Math.max(page, 1), pageCount);
  return (
    <nav
      aria-label={label}
      className="mt-3 flex flex-wrap items-center justify-between gap-2 text-[10px] text-slate-500"
    >
      <Button
        variant="ghost"
        className="px-2 py-1 text-[10px]"
        disabled={loading || current <= 1}
        onClick={() => onChange(current - 1)}
        aria-label={`${label}：上一页`}
      >
        上一页
      </Button>
      <span className="tabular-nums" aria-live="polite">
        第 {current} / {pageCount} 页 · 共 {total} 条
      </span>
      <Button
        variant="ghost"
        className="px-2 py-1 text-[10px]"
        disabled={loading || current >= pageCount}
        onClick={() => onChange(current + 1)}
        aria-label={`${label}：下一页`}
      >
        下一页
      </Button>
    </nav>
  );
}
