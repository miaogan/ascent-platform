import { Button } from "../ui";
import { Modal } from "./Modal";

export interface NoticeModalProps {
  open: boolean;
  title: string;
  message: string;
  /** 主行动作（例如「去设置」），渲染为 primary 并默认拿到焦点。 */
  primaryLabel: string;
  onPrimary: () => void;
  /** 收敛动作默认「知道了」；Esc / 遮罩点击同样走这里。 */
  closeLabel?: string;
  onClose: () => void;
}

/**
 * 告知型 Modal（与 code_learning `ui/NoticeModal` 同一语义）：
 * 主动作是 primary，Esc / 遮罩 / 关闭按钮都只做关闭，不执行主动作。
 */
export function NoticeModal({
  open,
  title,
  message,
  primaryLabel,
  onPrimary,
  closeLabel = "知道了",
  onClose,
}: NoticeModalProps) {
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={title}
      hideCloseButton
      maxWidthClassName="max-w-md"
      footer={
        <>
          <Button onClick={onPrimary}>{primaryLabel}</Button>
          <Button variant="ghost" onClick={onClose}>
            {closeLabel}
          </Button>
        </>
      }
    >
      <p className="text-xs leading-relaxed text-slate-400">{message}</p>
    </Modal>
  );
}
