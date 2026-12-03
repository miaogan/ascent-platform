import { useEffect, useRef, useState } from "react";

/** 淡出时长：与 transition-opacity duration-100 对齐；退场期间元素仍在树上。 */
const EXIT_MS = 100;

export interface ToastProps {
  message: string;
  /** 自增序号：停留期内再次触发同一文案时重启计时。 */
  seq?: number;
  /** 停留时长，默认 2000ms。 */
  durationMs?: number;
  onClose: () => void;
  className?: string;
}

/**
 * 轻量成功反馈（与 code_learning `ui/Toast` 同一计时契约）：
 * 自持「停留 durationMs → 淡出 EXIT_MS → onClose」。刻意不提供 error tone，
 * 失败提示继续走页内常驻文本，避免误用成错误弹窗。
 */
export function Toast({
  message,
  seq = 0,
  durationMs = 2000,
  onClose,
  className = "",
}: ToastProps) {
  const [closing, setClosing] = useState(false);
  const onCloseRef = useRef(onClose);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    setClosing(false);
    const holdTimer = window.setTimeout(() => setClosing(true), durationMs);
    const exitTimer = window.setTimeout(() => onCloseRef.current(), durationMs + EXIT_MS);
    return () => {
      window.clearTimeout(holdTimer);
      window.clearTimeout(exitTimer);
    };
  }, [message, seq, durationMs]);

  return (
    <div
      role="status"
      aria-live="polite"
      className={`pointer-events-none fixed bottom-6 right-6 z-[60] max-w-sm rounded-xl border border-white/10 bg-ink-900/95 px-4 py-2.5 text-xs text-emerald-300 shadow-2xl shadow-black/60 backdrop-blur transition-opacity duration-100 ${
        closing ? "opacity-0" : "opacity-100"
      } ${className}`}
    >
      {message}
    </div>
  );
}
