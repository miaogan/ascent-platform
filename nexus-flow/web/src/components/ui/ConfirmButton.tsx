import { useEffect, useState } from "react";

import { Button } from "../ui";

export interface ConfirmButtonProps {
  label: string;
  confirmLabel: string;
  onConfirm: () => void;
  className?: string;
  disabled?: boolean;
  /** 二击确认的有效窗口，默认 4s；超时自动复位。 */
  resetMs?: number;
}

/**
 * 二击确认按钮（与 code_learning `ui/ConfirmButton` 同一契约）：
 * 第一次点击进入 danger 态，窗口内再点才执行；用于表格行内低风险删除。
 * 画布级破坏性操作请用 `ConfirmModal`，不要用二击按钮。
 */
export function ConfirmButton({
  label,
  confirmLabel,
  onConfirm,
  className = "",
  disabled = false,
  resetMs = 4000,
}: ConfirmButtonProps) {
  const [armed, setArmed] = useState(false);

  useEffect(() => {
    if (!armed) return undefined;
    const timer = window.setTimeout(() => setArmed(false), resetMs);
    return () => window.clearTimeout(timer);
  }, [armed, resetMs]);

  return (
    <Button
      variant={armed ? "danger" : "ghost"}
      className={className}
      disabled={disabled}
      onClick={() => {
        if (armed) {
          setArmed(false);
          onConfirm();
          return;
        }
        setArmed(true);
      }}
    >
      {armed ? confirmLabel : label}
    </Button>
  );
}
