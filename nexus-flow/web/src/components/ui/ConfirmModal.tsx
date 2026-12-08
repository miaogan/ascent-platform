import { Button } from "../ui";
import { Modal } from "./Modal";

export interface ConfirmModalProps {
  open: boolean;
  title: string;
  message: string;
  /** 主动作（例如「仍然离开」）；渲染为 ghost，避免误触。 */
  confirmLabel: string;
  /** 安全动作（例如「留在本页」）；渲染为 primary 并默认拿到焦点。 */
  cancelLabel: string;
  onConfirm: () => void;
  onCancel: () => void;
  busy?: boolean;
}

/**
 * 确认 Modal（与 code_learning `ui/ConfirmModal` 同一语义）：
 * 安全动作是 primary 且首焦点，做错会丢东西的动作用 ghost —— 误触代价最小。
 */
export function ConfirmModal({
  open,
  title,
  message,
  confirmLabel,
  cancelLabel,
  onConfirm,
  onCancel,
  busy = false,
}: ConfirmModalProps) {
  return (
    <Modal
      open={open}
      onClose={onCancel}
      title={title}
      closeDisabled={busy}
      hideCloseButton
      maxWidthClassName="max-w-md"
      footer={
        <>
          <Button onClick={onCancel} disabled={busy}>
            {cancelLabel}
          </Button>
          <Button variant="ghost" onClick={onConfirm} disabled={busy}>
            {confirmLabel}
          </Button>
        </>
      }
    >
      <p className="text-xs leading-relaxed text-slate-400">{message}</p>
    </Modal>
  );
}
