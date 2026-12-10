import { lazy, Suspense } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import Layout from "./components/Layout";
import ErrorBoundary from "./components/ErrorBoundary";
import { Spinner } from "./components/ui";
import Dashboard from "./pages/Dashboard";
import NotFoundPage from "./pages/NotFound";

// 大页面按需加载：VoiceWorkbenchPage / Workflow / Chat / TrajectoryView
// 单文件都在千行以上，全部塞进主包会让首屏 JS 超过 700 KB。
const Files = lazy(() => import("./pages/Files"));
const Tasks = lazy(() => import("./pages/Tasks"));
const Search = lazy(() => import("./pages/Search"));
const Chat = lazy(() => import("./pages/Chat"));
const Workflow = lazy(() => import("./pages/Workflow"));
const Sandbox = lazy(() => import("./pages/Sandbox"));
const Login = lazy(() => import("./pages/Login"));
const Users = lazy(() => import("./pages/Users"));
const SubAgents = lazy(() => import("./pages/SubAgents"));
const Approvals = lazy(() => import("./pages/Approvals"));
const Audit = lazy(() => import("./pages/Audit"));
const ApiKeys = lazy(() => import("./pages/ApiKeys"));
const Webhooks = lazy(() => import("./pages/Webhooks"));
const Connectors = lazy(() => import("./pages/Connectors"));
const Feedback = lazy(() => import("./pages/Feedback"));
const Guardrail = lazy(() => import("./pages/Guardrail"));
const VoiceWorkbenchPage = lazy(
  () => import("./features/voice-workbench/VoiceWorkbenchPage"),
);

function PageFallback() {
  return (
    <div className="flex min-h-[40vh] items-center justify-center gap-2 text-xs text-slate-500">
      <Spinner className="h-4 w-4" /> 正在加载页面…
    </div>
  );
}

function page(node: React.ReactNode, label: string) {
  return (
    <ErrorBoundary label={label}>
      <Suspense fallback={<PageFallback />}>{node}</Suspense>
    </ErrorBoundary>
  );
}

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={page(<Login />, "登录")} />
      <Route element={<Layout />}>
        <Route index element={page(<Dashboard />, "概览")} />
        <Route path="/files" element={page(<Files />, "文件管理")} />
        <Route path="/tasks" element={page(<Tasks />, "任务中心")} />
        <Route path="/search" element={page(<Search />, "检索测试")} />
        <Route path="/chat" element={page(<Chat />, "智能问答")} />
        <Route path="/workflow" element={page(<Workflow />, "工作流编排")} />
        <Route path="/approvals" element={page(<Approvals />, "审批中心")} />
        <Route path="/audit" element={page(<Audit />, "审计日志")} />
        <Route path="/guardrail" element={page(<Guardrail />, "内容门禁")} />
        <Route
          path="/voice-workbench"
          element={page(<VoiceWorkbenchPage />, "语音工作台")}
        />
        <Route path="/sandbox" element={page(<Sandbox />, "沙箱 Playground")} />
        <Route
          path="/subagents"
          element={page(<SubAgents />, "SubAgent 管理")}
        />
        <Route path="/users" element={page(<Users />, "用户管理")} />
        <Route path="/api-keys" element={page(<ApiKeys />, "API Key")} />
        <Route path="/webhooks" element={page(<Webhooks />, "Webhook")} />
        <Route
          path="/connectors"
          element={page(<Connectors />, "数据连接器")}
        />
        <Route path="/feedback" element={page(<Feedback />, "反馈审阅")} />
        {/* 旧路径重定向保留，其余落到真正的 404 页而不是静默跳首页。 */}
        <Route path="/home" element={<Navigate to="/" replace />} />
        <Route path="*" element={page(<NotFoundPage />, "页面不存在")} />
      </Route>
    </Routes>
  );
}
