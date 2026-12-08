import { useCallback, useId, useRef, type ReactNode, type RefObject } from "react";

import { useModalFocus } from "../../lib/useModalFocus";

export interface ModalProps {
  open: boolean;
  onClose: () => void;
  title?: ReactNode;
  description?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  /** 面板最大宽度，默认 max-w-lg。 */
  maxWidthClassName?: string;
  panelClassName?: string;
  /** 关闭按钮文案；默认「关闭」。 */
  closeLabel?: string;
  /** 保存 / 发布中时禁止 Esc、遮罩与按钮关闭。 */
  closeDisabled?: boolean;
  /** 表单型弹窗可指定首焦点；缺省聚焦面板内第一个可聚焦控件。 */
  initialFocusRef?: RefObject<HTMLElement | null>;
  /** 没有 title 时的无障碍名称。 */
  ariaLabel?: string;
  /** 需要把关闭动作全部收进 footer 时隐藏右上角关闭按钮。 */
  hideCloseButton?: boolean;
}

/**
 * 统一 Modal 壳（与 code_learning `ui/ConfirmModal` / `NoticeModal` 同一行为契约）：
 * Esc / 遮罩关闭、点内容不关闭、焦点锁在面板内、关闭后焦点归还触发元素。
 *
 * **in-tree 渲染**：`nexus-flow/web/src/index.css` 的 `.dsh-shell` 会在作用域内覆盖
 * `--nf-accent-rgb`，portal 到 body 会丢失该主题；因此不引入 portal。
 */
export function Modal({
  open,
  onClose,
  title,
  description,
  children,
  footer,
  maxWidthClassName = "max-w-lg",
  panelClassName = "",
  closeLabel = "关闭",
  closeDisabled = false,
  initialFocusRef,
  ariaLabel,
  hideCloseButton = false,
}: ModalProps) {
  const dialogRef = useRef<HTMLDivElement>(null);
  const titleId = useId();

  // 保存 / 发布中时连 Esc 也不能关闭：把守卫包在传给焦点治理的回调里。
  const requestClose = useCallback(() => {
    if (!closeDisabled) onClose();
  }, [closeDisabled, onClose]);

  useModalFocus(open, dialogRef, requestClose, initialFocusRef);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !closeDisabled) onClose();
      }}
    >
      <div
        ref={dialogRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-labelledby={title !== undefined ? titleId : undefined}
        aria-label={title === undefined ? ariaLabel : undefined}
        className={`panel flex max-h-[86vh] w-full ${maxWidthClassName} flex-col p-5 outline-none ${panelClassName}`}
        onMouseDown={(event) => event.stopPropagation()}
      >
        {(title !== undefined || description !== undefined || !hideCloseButton) && (
          <div className="mb-3 flex items-start justify-between gap-3">
            <div className="min-w-0">
              {title !== undefined && (
                <h3 id={titleId} className="panel-title">
                  {title}
                </h3>
              )}
              {description !== undefined && (
                <p className="mt-1 text-[10px] text-slate-500">{description}</p>
              )}
            </div>
            {!hideCloseButton && (
              <button
                type="button"
                onClick={onClose}
                disabled={closeDisabled}
                className="shrink-0 rounded px-2 py-0.5 text-xs text-slate-400 transition hover:bg-white/5 hover:text-slate-200 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {closeLabel}
              </button>
            )}
          </div>
        )}
        <div className="min-h-0 flex-1 overflow-auto">{children}</div>
        {footer !== undefined && (
          <div className="mt-4 flex items-center justify-end gap-2">{footer}</div>
        )}
      </div>
    </div>
  );
}
