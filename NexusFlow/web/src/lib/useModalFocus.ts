import { useCallback, useEffect, useRef } from "react";
import type { RefObject } from "react";

/** 可聚焦元素选择器：Modal 内 Tab 循环只在可见、可用的控件之间走。 */
const FOCUSABLE =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * Modal 焦点治理（与 code_learning/frontend/src/lib/useModalFocus.ts 同一契约）：
 * 打开即入首控件、Tab / Shift+Tab 首尾循环、Esc 交由调用方、关闭后焦点归还触发元素。
 *
 * `initialFocusRef` 可选：表单型弹窗用它把焦点放到第一个输入框；不传则聚焦面板内
 * 第一个可聚焦控件。首焦点仍由**渲染顺序**决定，Confirm/Notice 通过调整按钮顺序
 * 让安全动作或主动作拿到焦点。
 */
export function useModalFocus(
  open: boolean,
  dialogRef: RefObject<HTMLDivElement | null>,
  onEscape: () => void,
  initialFocusRef?: RefObject<HTMLElement | null>,
): void {
  const escapeRef = useRef(onEscape);
  const restoreRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    escapeRef.current = onEscape;
  }, [onEscape]);

  const focusables = useCallback((): HTMLElement[] => {
    const root = dialogRef.current;
    if (root === null) return [];
    return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE));
  }, [dialogRef]);

  useEffect(() => {
    if (!open) return undefined;
    restoreRef.current = document.activeElement as HTMLElement | null;
    const target = initialFocusRef?.current ?? focusables()[0] ?? dialogRef.current;
    target?.focus();

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        escapeRef.current();
        return;
      }
      if (event.key !== "Tab") return;
      const items = focusables();
      if (items.length === 0) {
        event.preventDefault();
        return;
      }
      const first = items[0];
      const last = items[items.length - 1];
      const active = document.activeElement;
      if (
        event.shiftKey &&
        (active === first || active === null || !dialogRef.current?.contains(active))
      ) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && active === last) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener("keydown", handleKeyDown, true);
    return () => {
      document.removeEventListener("keydown", handleKeyDown, true);
      const restore = restoreRef.current;
      restoreRef.current = null;
      if (restore !== null && typeof restore.focus === "function") restore.focus();
    };
  }, [open, focusables, dialogRef, initialFocusRef]);
}
