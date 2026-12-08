import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";

import { Button } from "../../ui";
import { ConfirmModal } from "../ConfirmModal";
import { Modal } from "../Modal";
import { NoticeModal } from "../NoticeModal";

function Harness() {
  const [open, setOpen] = useState(false);
  return (
    <div>
      <button type="button" onClick={() => setOpen(true)}>
        打开
      </button>
      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title="测试弹窗"
        hideCloseButton
        footer={
          <>
            <Button onClick={() => setOpen(false)}>取消</Button>
            <Button variant="ghost" onClick={() => setOpen(false)}>
              确定
            </Button>
          </>
        }
      >
        <input aria-label="名称" />
      </Modal>
    </div>
  );
}

describe("Modal", () => {
  it("打开后首焦点落在第一个可聚焦控件，Esc 关闭并归还焦点", () => {
    const onClose = vi.fn();
    const { rerender } = render(
      <Modal open onClose={onClose} title="标题" hideCloseButton footer={<Button>确认</Button>}>
        <p>内容</p>
      </Modal>,
    );
    const dialog = screen.getByRole("dialog");
    expect(dialog.getAttribute("aria-modal")).toBe("true");
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "确认" }));

    fireEvent.keyDown(document, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);

    rerender(
      <Modal open={false} onClose={onClose} title="标题" hideCloseButton footer={<Button>确认</Button>}>
        <p>内容</p>
      </Modal>,
    );
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("遮罩按下关闭，点面板内容不关闭", () => {
    const onClose = vi.fn();
    render(
      <Modal open onClose={onClose} title="标题" hideCloseButton footer={<Button>确认</Button>}>
        <p>内容</p>
      </Modal>,
    );
    fireEvent.mouseDown(screen.getByRole("dialog"));
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.mouseDown(screen.getByRole("dialog").parentElement as HTMLElement);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("Tab 在首尾控件间循环，关闭后焦点回到触发元素", () => {
    render(<Harness />);
    const trigger = screen.getByRole("button", { name: "打开" });
    trigger.focus();
    fireEvent.click(trigger);

    const input = screen.getByLabelText("名称");
    const confirm = screen.getByRole("button", { name: "确定" });
    expect(document.activeElement).toBe(input);

    confirm.focus();
    fireEvent.keyDown(document, { key: "Tab" });
    expect(document.activeElement).toBe(input);

    input.focus();
    fireEvent.keyDown(document, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(confirm);

    fireEvent.keyDown(document, { key: "Escape" });
    expect(document.activeElement).toBe(trigger);
  });

  it("closeDisabled 时 Esc 与遮罩都不关闭", () => {
    const onClose = vi.fn();
    render(
      <Modal open onClose={onClose} title="保存中" closeDisabled hideCloseButton>
        <p>内容</p>
      </Modal>,
    );
    fireEvent.keyDown(document, { key: "Escape" });
    fireEvent.mouseDown(screen.getByRole("dialog").parentElement as HTMLElement);
    expect(onClose).not.toHaveBeenCalled();
  });
});

describe("ConfirmModal / NoticeModal", () => {
  it("确认弹窗把安全动作（取消）放在首位并拿到焦点", () => {
    render(
      <ConfirmModal
        open
        title="离开？"
        message="未保存的修改会丢失"
        confirmLabel="仍然离开"
        cancelLabel="留在本页"
        onConfirm={vi.fn()}
        onCancel={vi.fn()}
      />,
    );
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "留在本页" }));
    expect(screen.queryByRole("button", { name: "仍然离开" })).not.toBeNull();
  });

  it("告知弹窗把主动作放在首位并拿到焦点", () => {
    render(
      <NoticeModal
        open
        title="需要配置"
        message="请先填写 API Key"
        primaryLabel="去设置"
        onPrimary={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "去设置" }));
    expect(screen.queryByRole("button", { name: "知道了" })).not.toBeNull();
  });
});
