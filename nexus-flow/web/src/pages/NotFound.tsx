import { Link } from "react-router-dom";
import { Button, EmptyState, PageHeader } from "../components/ui";

export default function NotFoundPage() {
  return (
    <div>
      <PageHeader title="页面不存在" description="这个地址不属于 NexusFlow 控制台" />
      <div className="panel">
        <EmptyState
          icon="?"
          title="404 · 没有这个页面"
          hint="地址可能已变更，或你访问的模块对当前账号不可见。"
        />
        <div className="flex justify-center pb-6">
          <Link to="/">
            <Button>回到概览</Button>
          </Link>
        </div>
      </div>
    </div>
  );
}
