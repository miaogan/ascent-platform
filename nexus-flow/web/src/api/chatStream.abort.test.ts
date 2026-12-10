import { beforeEach, describe, expect, it, vi } from "vitest";
import { chatStream } from "./client";

// 聊天流必须能被用户中断。中断后保留已输出的半截回答由 Chat 页面负责，
// 这里只保证：signal 传到 fetch、reader 被 cancel、并抛出可识别的 AbortError。

function sseResponse(chunks: string[]): Response {
  let i = 0;
  const encoder = new TextEncoder();
  return {
    ok: true,
    status: 200,
    body: {
      getReader: () => ({
        read: async () => {
          if (i >= chunks.length) return { value: undefined, done: true };
          return { value: encoder.encode(chunks[i++]), done: false };
        },
        cancel: vi.fn(async () => ({ done: true })),
        releaseLock: vi.fn(),
      }),
    },
  } as unknown as Response;
}

const fetchMock = vi.fn<typeof fetch>();

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  localStorage.clear();
});

describe("chatStream abort", () => {
  it("把 signal 透传给 fetch", async () => {
    const controller = new AbortController();
    fetchMock.mockResolvedValueOnce(
      sseResponse(["data: {\"type\":\"done\",\"answer\":\"ok\"}\n\n"]),
    );
    await chatStream("q", undefined, {}, "default", "", controller.signal);
    const init = fetchMock.mock.calls[0][1];
    expect(init?.signal).toBe(controller.signal);
  });

  it("中断后抛出 AbortError，不再继续读后续 chunk", async () => {
    const controller = new AbortController();
    const tokens: string[] = [];
    fetchMock.mockResolvedValueOnce(
      sseResponse([
        'data: {"type":"token","content":"前半"}\n\n',
        'data: {"type":"token","content":"后半"}\n\n',
        'data: {"type":"done","answer":"x"}\n\n',
      ]),
    );

    const promise = chatStream("q", undefined, {
      onToken: (text) => {
        tokens.push(text);
        controller.abort();
      },
    }, "default", "", controller.signal);

    await expect(promise).rejects.toMatchObject({ name: "AbortError" });
    expect(tokens).toEqual(["前半"]);
  });

  it("cancel 让 read 返回 done 时仍抛 AbortError", async () => {
    const controller = new AbortController();
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      body: {
        getReader: () => {
          let yielded = false;
          return {
            // 第一次返回 token，之后模拟 cancel 导致的 done=true
            read: async () => {
              if (!yielded) {
                yielded = true;
                return {
                  value: new TextEncoder().encode(
                    'data: {"type":"token","content":"半截"}\n\n',
                  ),
                  done: false,
                };
              }
              return { value: undefined, done: true };
            },
            cancel: async () => ({ done: true }),
            releaseLock: vi.fn(),
          };
        },
      },
    } as unknown as Response);

    const tokens: string[] = [];
    const promise = chatStream("q", undefined, {
      onToken: (t) => {
        tokens.push(t);
        controller.abort();
      },
    }, "default", "", controller.signal);

    await expect(promise).rejects.toMatchObject({ name: "AbortError" });
    expect(tokens).toEqual(["半截"]);
  });

  it("未中断时正常读完并触发 onDone", async () => {
    const onDone = vi.fn();
    fetchMock.mockResolvedValueOnce(
      sseResponse([
        'data: {"type":"token","content":"hi"}\n\n',
        `data: ${JSON.stringify({ type: "done", answer: "hi" })}\n\n`,
      ]),
    );

    const onToken = vi.fn();
    await chatStream("q", undefined, { onToken, onDone });
    expect(onToken).toHaveBeenCalledWith("hi");
    expect(onDone).toHaveBeenCalledWith(
      expect.objectContaining({ answer: "hi" }),
    );
  });
});
