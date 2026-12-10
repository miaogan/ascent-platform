import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  clearAuth,
  deleteWorkflowDefinition,
  fetchMediaObjectURL,
  fetchVoiceAssetBlob,
  getMe,
  setAuth,
  setToken,
} from "./client";

// 统一请求层的 401 刷新曾经只覆盖 request()，直连 fetch 的调用在 token 过期时
// 直接失败。这些用例把所有「必须走刷新」的入口都钉住，防止以后再有人改回裸 fetch。

const REFRESH_TOKEN_KEY = "nf_admin_refresh_token";

function makeResponse(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
    blob: async () => new Blob([JSON.stringify(body)]),
  } as Response;
}

function loginPayload() {
  return {
    access_token: "fresh-token",
    refresh_token: "fresh-refresh",
    expires_in: 3600,
    user: {
      id: "u1",
      tenant_id: "default",
      username: "tester",
      email: "",
      roles: [],
      departments: [],
      status: "active",
      created_at: "",
      updated_at: "",
    },
  };
}

function authOf(call: number): string | null {
  const init = fetchMock.mock.calls[call]?.[1];
  if (!init) return null;
  return new Headers(init.headers).get("Authorization");
}

const fetchMock = vi.fn<typeof fetch>();

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  // tryRefresh 失败会 assign 到 /login；jsdom 不支持真实导航，避免告警噪音。
  Object.defineProperty(window, "location", {
    configurable: true,
    value: { ...window.location, assign: vi.fn() },
  });
  localStorage.clear();
  setAuth(loginPayload());
  setToken("stale-token");
});

describe("401 refresh on every authenticated entry point", () => {
  it("getMe: 401 -> refresh -> retry with new token", async () => {
    fetchMock
      .mockResolvedValueOnce(makeResponse(401, { error: "expired" }))
      .mockResolvedValueOnce(makeResponse(200, {
        access_token: "fresh-token",
        refresh_token: "fresh-refresh",
        expires_in: 3600,
        user: loginPayload().user,
      }))
      .mockResolvedValueOnce(makeResponse(200, {
        tenant_id: "default",
        user_id: "u1",
        roles: [],
      }));

    const me = await getMe();
    expect(me.tenant_id).toBe("default");
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(authOf(0)).toBe("Bearer stale-token");
    // 刷新端点本身用 JSON body，不带 Authorization
    expect(authOf(1)).toBeNull();
    expect(authOf(2)).toBe("Bearer fresh-token");
  });

  it("uploadFile: FormData body survives the retry", async () => {
    const file = new File(["hello"], "a.txt", { type: "text/plain" });
    fetchMock
      .mockResolvedValueOnce(makeResponse(401, { error: "expired" }))
      .mockResolvedValueOnce(makeResponse(200, loginPayload()))
      .mockResolvedValueOnce(makeResponse(202, {
        task_id: "t1",
        status: "PENDING",
        message: "ok",
      }));

    const { uploadFile } = await import("./client");
    const result = await uploadFile(file, { source: "test" }, "kb-1");
    expect(result.task_id).toBe("t1");
    expect(fetchMock).toHaveBeenCalledTimes(3);
    // 两次上传请求都是 multipart，且都带 kb_id
    for (const i of [0, 2]) {
      const init = fetchMock.mock.calls[i][1];
      expect(init?.method).toBe("POST");
      expect((init?.body as FormData).get("kb_id")).toBe("kb-1");
      expect((init?.body as FormData).get("file")).toBeInstanceOf(File);
    }
  });

  it("fetchVoiceAssetBlob: 401 -> refresh -> retry", async () => {
    fetchMock
      .mockResolvedValueOnce(makeResponse(401, { error: "expired" }))
      .mockResolvedValueOnce(makeResponse(200, loginPayload()))
      .mockResolvedValueOnce(makeResponse(200, {}));

    const blob = await fetchVoiceAssetBlob("asset-1");
    expect(blob).toBeInstanceOf(Blob);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(authOf(2)).toBe("Bearer fresh-token");
  });

  it("fetchMediaObjectURL: 401 -> refresh -> retry", async () => {
    fetchMock
      .mockResolvedValueOnce(makeResponse(401, { error: "expired" }))
      .mockResolvedValueOnce(makeResponse(200, loginPayload()))
      .mockResolvedValueOnce(makeResponse(200, {}));

    const url = await fetchMediaObjectURL("/v1/media?key=img");
    expect(url.startsWith("blob:")).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(authOf(2)).toBe("Bearer fresh-token");
    expect(fetchMediaObjectURL).toBeDefined();
  });

  it("deleteWorkflowDefinition: 401 -> refresh -> retry", async () => {
    fetchMock
      .mockResolvedValueOnce(makeResponse(401, { error: "expired" }))
      .mockResolvedValueOnce(makeResponse(200, loginPayload()))
      .mockResolvedValueOnce(makeResponse(200, { success: true, found: true }));

    const res = await deleteWorkflowDefinition("wf-1");
    expect(res.found).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(fetchMock.mock.calls[2][1]?.method).toBe("DELETE");
    expect(authOf(2)).toBe("Bearer fresh-token");
  });

  it("外部 media URL 不带 Bearer token", async () => {
    fetchMock.mockResolvedValueOnce(makeResponse(200, {}));
    await fetchMediaObjectURL("https://cdn.example.com/img.png");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(authOf(0)).toBeNull();
  });

  it("refresh 失败时不重发原始请求", async () => {
    fetchMock
      .mockResolvedValueOnce(makeResponse(401, { error: "expired" }))
      .mockResolvedValueOnce(makeResponse(401, { error: "refresh expired" }));

    await expect(getMe()).rejects.toMatchObject({ status: 401 });
    // 第二次是 refresh；原请求不应被重发
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("clearAuth 后 refresh token 不再可用", () => {
    clearAuth();
    expect(localStorage.getItem(REFRESH_TOKEN_KEY)).toBeNull();
  });
});
