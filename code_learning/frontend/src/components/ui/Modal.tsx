import { useId, useRef, type ReactNode, type RefObject } from 'react'
import { useModalFocus } from '../../lib/useModalFocus'

export interface ModalProps {
  open: boolean
  title: string
  /** 说明文案；不传则 `aria-describedby` 不出现。 */
  message?: string
  /** Esc / 遮罩 / 次级动作统一走这里。 */
  onClose: () => void
  /** 动作区；渲染顺序即首焦点顺序（确认框安全动作放前面，告知框主动作放前面）。 */
  actions: ReactNode
  /** 表单型弹窗可指定首焦点；缺省聚焦动作区第一个控件。 */
  initialFocusRef?: RefObject<HTMLElement | null>
}

/**
 * 统一 Modal 壳：遮罩、标题、说明、动作区与焦点治理只写一处。
 * ConfirmModal / NoticeModal 只负责决定动作顺序与语义，不再各自复制 20 行结构。
 */
export function Modal({ open, title, message, onClose, actions, initialFocusRef }: ModalProps) {
  const dialogRef = useRef<HTMLDivElement>(null)
  const titleId = useId()
  const messageId = useId()

  useModalFocus(open, dialogRef, onClose, initialFocusRef)

  if (!open) return null

  return (
    <div
      className="sc-modal-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <div
        ref={dialogRef}
        className="sc-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={message !== undefined ? messageId : undefined}
      >
        <h2 className="sc-modal-title" id={titleId}>
          {title}
        </h2>
        {message !== undefined && (
          <p className="sc-modal-message" id={messageId}>
            {message}
          </p>
        )}
        <div className="sc-modal-actions">{actions}</div>
      </div>
    </div>
  )
}
