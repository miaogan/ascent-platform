import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { createPortal } from "react-dom";

import { usePrefersNativeSelect } from "../../lib/usePrefersNativeSelect";

export interface SelectOption {
  value: string;
  label: string;
  disabled?: boolean;
}

/**
 * 自绘单选下拉（与 code_learning `ui/Select` 同一交互契约）：
 * - 桌面：portal 弹层 + `role=listbox` + `aria-activedescendant`，↑↓/Home/End/Enter/Space/Esc/Tab 全覆盖；
 * - 粗指针 / 窄屏：渲染原生 `<select>`，使用系统底部弹层，免去自绘定位与主题问题。
 *
 * `className` 同时作用于触发按钮与原生 select，保持各页面原有尺寸。
 */
export function Select({
  value,
  options,
  onChange,
  placeholder = "请选择",
  disabled = false,
  title,
  className = "",
  ariaLabel,
  id,
}: {
  value: string;
  options: SelectOption[];
  onChange: (value: string) => void;
  placeholder?: string;
  disabled?: boolean;
  title?: string;
  className?: string;
  ariaLabel?: string;
  id?: string;
}) {
  const prefersNative = usePrefersNativeSelect();
  const reactId = useId();
  const listId = `${reactId}-listbox`;
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const [rect, setRect] = useState<{ left: number; top: number; bottom: number; width: number } | null>(
    null,
  );
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  const selected = options.find((option) => option.value === value);
  const label = selected?.label ?? (value || placeholder);

  const openMenu = () => {
    const el = triggerRef.current;
    if (!el || disabled) return;
    const box = el.getBoundingClientRect();
    const width = Math.min(Math.max(box.width, 180), window.innerWidth - 16);
    setRect({
      left: Math.min(box.left, window.innerWidth - width - 8),
      top: box.bottom + 6,
      bottom: window.innerHeight - box.top + 6,
      width,
    });
    const index = options.findIndex((option) => option.value === value);
    setActive(index >= 0 ? index : 0);
    setOpen(true);
  };

  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => {
      const target = event.target as Node;
      if (triggerRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      setOpen(false);
    };
    const close = () => setOpen(false);
    const onScroll = (event: Event) => {
      // Scrolling the option list itself must not dismiss it.
      if (menuRef.current?.contains(event.target as Node)) return;
      setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    window.addEventListener("resize", close);
    window.addEventListener("scroll", onScroll, true);
    return () => {
      document.removeEventListener("mousedown", onDown);
      window.removeEventListener("resize", close);
      window.removeEventListener("scroll", onScroll, true);
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    menuRef.current
      ?.querySelector<HTMLElement>(`[data-index="${active}"]`)
      ?.scrollIntoView({ block: "nearest" });
  }, [active, open]);

  if (prefersNative) {
    return (
      <select
        id={id}
        title={title}
        aria-label={ariaLabel}
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
        className={`rounded-lg border border-white/10 bg-ink-950 px-2.5 py-1.5 text-[11px] text-slate-200 outline-none focus:border-accent/40 disabled:cursor-not-allowed disabled:opacity-60 ${className}`}
      >
        {options.length === 0 && <option value="">{placeholder}</option>}
        {options.map((option) => (
          <option key={option.value} value={option.value} disabled={option.disabled}>
            {option.label}
          </option>
        ))}
      </select>
    );
  }

  const choose = (option: SelectOption) => {
    if (option.disabled) return;
    onChange(option.value);
    setOpen(false);
    triggerRef.current?.focus();
  };

  const move = (step: number) => {
    if (options.length === 0) return;
    let next = active;
    for (let i = 0; i < options.length; i += 1) {
      next = (next + step + options.length) % options.length;
      if (!options[next].disabled) {
        setActive(next);
        return;
      }
    }
  };

  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (disabled) return;
    if (!open) {
      if (
        event.key === "ArrowDown" ||
        event.key === "ArrowUp" ||
        event.key === "Enter" ||
        event.key === " "
      ) {
        event.preventDefault();
        openMenu();
      }
      return;
    }
    switch (event.key) {
      case "Escape":
        event.preventDefault();
        setOpen(false);
        break;
      case "ArrowDown":
        event.preventDefault();
        move(1);
        break;
      case "ArrowUp":
        event.preventDefault();
        move(-1);
        break;
      case "Home":
        event.preventDefault();
        setActive(0);
        break;
      case "End":
        event.preventDefault();
        setActive(options.length - 1);
        break;
      case "Enter":
      case " ":
        event.preventDefault();
        if (options[active]) choose(options[active]);
        break;
      case "Tab":
        // Tab 不拦截默认行为，只收起弹层；焦点继续按浏览器顺序移动。
        setOpen(false);
        break;
      default:
        break;
    }
  };

  const menu =
    open && rect
      ? createPortal(
          <div
            ref={menuRef}
            id={listId}
            role="listbox"
            aria-label={ariaLabel}
            tabIndex={-1}
            style={{
              position: "fixed",
              left: rect.left,
              width: rect.width,
              zIndex: 1000,
              ...(rect.top + 280 > window.innerHeight
                ? { bottom: rect.bottom }
                : { top: rect.top }),
            }}
            className="max-h-64 overflow-y-auto rounded-xl border border-white/10 bg-ink-900/95 p-1 shadow-2xl shadow-black/60 backdrop-blur"
          >
            {options.length === 0 ? (
              <p className="px-2.5 py-2 text-[11px] text-slate-500">暂无可选项</p>
            ) : (
              options.map((option, index) => {
                const isSelected = option.value === value;
                return (
                  <button
                    key={option.value}
                    id={`${listId}-opt-${index}`}
                    type="button"
                    role="option"
                    aria-selected={isSelected}
                    data-index={index}
                    disabled={option.disabled}
                    onMouseDown={(event) => event.preventDefault()}
                    onMouseEnter={() => setActive(index)}
                    onClick={() => choose(option)}
                    className={`flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-[11px] transition ${
                      isSelected
                        ? "bg-accent/10 text-accent"
                        : index === active
                          ? "bg-white/5 text-slate-100"
                          : "text-slate-300"
                    } ${option.disabled ? "cursor-not-allowed opacity-50" : ""}`}
                  >
                    <span className="min-w-0 truncate">{option.label}</span>
                    {isSelected && (
                      <svg
                        className="h-3 w-3 shrink-0"
                        viewBox="0 0 24 24"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="2.5"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      >
                        <polyline points="20 6 9 17 4 12" />
                      </svg>
                    )}
                  </button>
                );
              })
            )}
          </div>,
          document.body,
        )
      : null;

  return (
    <>
      <button
        ref={triggerRef}
        id={id}
        type="button"
        title={title}
        disabled={disabled}
        onClick={() => (open ? setOpen(false) : openMenu())}
        onKeyDown={onKeyDown}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-activedescendant={open ? `${listId}-opt-${active}` : undefined}
        aria-label={ariaLabel}
        className={`inline-flex items-center justify-between gap-2 rounded-lg border border-white/10 bg-ink-950 px-2.5 py-1.5 text-[11px] text-slate-200 outline-none transition hover:border-white/20 focus:border-accent/40 focus-visible:ring-2 focus-visible:ring-accent/20 disabled:cursor-not-allowed disabled:opacity-60 ${className}`}
      >
        <span className="min-w-0 truncate">{label}</span>
        <svg
          className={`h-3 w-3 shrink-0 text-slate-500 transition-transform ${open ? "rotate-180" : ""}`}
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
        >
          <polyline points="6 9 12 15 18 9" />
        </svg>
      </button>
      {menu}
    </>
  );
}
