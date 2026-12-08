import { useEffect, useState } from "react";

/**
 * 窄屏与触屏判定：系统选择器在手机上是底部弹层，体验优于任何自绘弹层，
 * 也免去弹层定位问题；桌面浏览器原生弹层无法跟随深色主题，才走自绘。
 *
 * 与 code-learning/frontend/src/lib/usePrefersNativeSelect.ts 同一契约。
 */
const NATIVE_QUERY = "(max-width: 640px), (pointer: coarse)";

export function usePrefersNativeSelect(): boolean {
  const [native, setNative] = useState(
    () =>
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia(NATIVE_QUERY).matches,
  );

  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const media = window.matchMedia(NATIVE_QUERY);
    const listener = (event: MediaQueryListEvent): void => setNative(event.matches);
    media.addEventListener("change", listener);
    return () => media.removeEventListener("change", listener);
  }, []);

  return native;
}
