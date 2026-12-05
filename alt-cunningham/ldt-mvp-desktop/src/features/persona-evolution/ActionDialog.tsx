import { useEffect, useRef } from 'react'

export default function ActionDialog({
  title,
  description,
  note,
  onNote,
  busy,
  error,
  ledgerChanged,
  confirmLabel,
  onConfirm,
  onClose,
}: {
  title: string
  description: string
  note: string
  onNote: (value: string) => void
  busy: boolean
  error: string
  ledgerChanged: boolean
  confirmLabel: string
  onConfirm: () => void
  onClose: () => void
}) {
  const noteRef = useRef<HTMLTextAreaElement>(null)

  const requestClose = () => {
    if (busy) return
    if (note.trim() && !window.confirm('说明尚未提交，确定放弃吗？')) return
    onClose()
  }

  useEffect(() => {
    noteRef.current?.focus()
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') requestClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

  return (
    <div className="modal-mask" role="presentation">
      <div
        className="modal persona-action-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="persona-action-title"
        aria-describedby="persona-action-description"
      >
        <div className="persona-dialog-heading">
          <div>
            <h3 id="persona-action-title">{title}</h3>
            <p id="persona-action-description">{description}</p>
          </div>
          <button
            type="button"
            className="persona-dialog-close"
            aria-label="关闭确认弹窗"
            disabled={busy}
            onClick={requestClose}
          >
            ×
          </button>
        </div>
        {ledgerChanged && (
          <div className="persona-module-error conflict" role="alert">
            <div>
              <strong>台账已变化</strong>
              <span>刚才的请求没有发送。已重新读取摘要，请确认后再次点击。</span>
            </div>
          </div>
        )}
        {error && <div className="persona-module-error" role="alert">{error}</div>}
        <label className="fld">
          <span>操作说明 <b aria-hidden="true">*</b></span>
          <textarea
            ref={noteRef}
            className="textarea"
            rows={4}
            value={note}
            disabled={busy}
            required
            aria-required="true"
            placeholder="说明为什么批准或回滚；该说明随版本审计记录保存。"
            onChange={(event) => onNote(event.target.value)}
          />
        </label>
        <div className="persona-dialog-actions">
          <button type="button" className="btn" disabled={busy} onClick={requestClose}>
            取消
          </button>
          <button
            type="button"
            className="btn primary"
            disabled={busy || !note.trim()}
            onClick={onConfirm}
          >
            {busy ? <><span className="spin-sm" />正在提交，不会重发</> : confirmLabel}
          </button>
        </div>
        {busy && (
          <p className="persona-dialog-lock" role="status">
            操作期间已锁定作用域与按钮。若结果未知，完成后只会进入核对流程。
          </p>
        )}
      </div>
    </div>
  )
}
