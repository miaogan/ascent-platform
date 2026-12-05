"""Learner-facing scenarios for the ERIS-21 acceptance pass."""

from __future__ import annotations

import time
import uuid
from urllib.parse import quote

from eris21_core import (
    ADMIN_PASSWORD,
    ENV,
    MARKER,
    TENANT,
    Runner,
    Scenario,
    error_code,
    response_summary,
)


def health(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            1,
            "platform-health",
            "平台基础",
            "统一入口、健康检查与关键依赖状态",
            "验证单机融合栈的用户入口、后端健康、平台组件能力和共享依赖是否同时可用。",
            ["单机融合栈已启动", "本地 .env 中存在测试管理员凭据"],
            [f"入口：{runner.base_url}", f"本次标记：{MARKER}"],
            [
                "请求统一入口 /health。",
                "读取 /admin/engine/api/v1/system/capabilities。",
                "核对 PostgreSQL、Redis、LlamaIndex/Qdrant 和模型能力的实际状态。",
            ],
            [
                "/health 返回 200，且 db_status=up、redis_status=up。",
                "平台能力接口返回 200，并列出组件状态。",
                "锁定依赖在证据中如实显示，不以空成功替代不可用。",
            ],
            cleanup_notes=["只读场景，没有创建测试对象。"],
        )
    )

    def body(sc: Scenario) -> None:
        health_response = runner.request("GET", "/health")
        health_response.raise_for_status()
        health_body = health_response.json()
        sc.require("entry /health 200", health_response.status_code == 200)
        sc.require("PostgreSQL up", health_body.get("db_status") == "up", str(health_body))
        sc.require("Redis up", health_body.get("redis_status") == "up", str(health_body))
        caps = runner.request("GET", f"{runner.gateway}/v1/system/capabilities")
        caps.raise_for_status()
        caps_body = caps.json()
        components = caps_body.get("components") or {}
        sc.require("platform capabilities 200", caps.status_code == 200)
        sc.require("capability inventory non-empty", bool(components), str(components))
        sc.actual.append(
            f"依赖状态：db={health_body.get('db_status')}, "
            f"redis={health_body.get('redis_status')}"
        )
        sc.actual.append(f"平台组件：{', '.join(sorted(components))}")
        runner.capture_evidence(
            sc,
            "health-and-dependencies",
            "平台健康与依赖证据",
            {"health": health_body, "capabilities": caps_body},
        )

    runner.run_scenario(s, body)
    return s


def entries(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            2,
            "entry-and-login",
            "身份与入口",
            "学习者登录、内嵌控制台与数字人公开入口",
            "确认 Ascent 学习者入口、NexusFlow 内嵌控制台入口和数字人公开入口都从真实运行态可达。",
            ["单机融合栈已启动", "数字人 Vite preview 与 Kokoro 服务已启动"],
            ["管理员账号 admin", "公开 /demo 使用绿色素材与 Kokoro"],
            [
                "打开学习者登录页并记录初始页面。",
                "通过统一入口登录并打开工作台。",
                "打开 /admin/engine/ 检查内嵌控制台。",
                "打开数字人 /demo 检查公开案例入口。",
            ],
            [
                "登录页和登录后工作台均返回真实页面。",
                "内嵌控制台使用同一 HttpOnly 登录态，不需要二次密码。",
                "数字人公开案例显示素材来源与语音运行态。",
            ],
            cleanup_notes=["只读与浏览器导航，没有创建业务对象。"],
        )
    )

    def body(sc: Scenario) -> None:
        page = runner.page()
        page.goto(runner.base_url, wait_until="domcontentloaded")
        page.wait_for_selector("input[type=text]")
        runner.screenshot_page(sc, page, "ascent-login")
        sc.require("Ascent login rendered", page.locator("input[type=text]").count() == 1)
        page.close()
        runner.login_browser()
        home = runner.capture_ui(sc, "/", "ascent-workbench", ready=".sc-topbar")
        sc.require("Ascent workbench rendered", bool(home["title"]))
        console = runner.capture_ui(
            sc,
            "/admin/engine/",
            "embedded-nexusflow-console",
            ready="body",
        )
        sc.require("embedded NexusFlow console rendered", "NexusFlow" in str(console))
        try:
            demo = runner.capture_ui(
                sc,
                "/demo",
                "digital-human-public-entry",
                ready=".quick-case-page",
                authenticated=False,
                base_url=runner.demo_url,
            )
            sc.require("digital human /demo rendered", "demo" in demo["url"])
        except Exception as exc:
            sc.blocked(
                "digital human /demo rendered",
                f"public preview unavailable at {runner.demo_url}/demo: "
                f"{type(exc).__name__}: {exc}",
            )
        runner.capture_evidence(
            sc,
            "entry-summary",
            "入口与导航运行证据",
            {"workbench": home, "console": console},
        )

    runner.run_scenario(s, body)
    return s


def identity(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            3,
            "identity-lifecycle",
            "身份与权限",
            "登录、刷新、登出与无效令牌",
            "验证身份令牌从签发到刷新、吊销和拒绝的完整生命周期。",
            ["统一身份服务与 Redis 可用", "测试管理员凭据有效"],
            [f"临时租户标识：{TENANT}", "不记录任何令牌明文"],
            [
                "通过统一入口登录并读取 /api/me。",
                "通过内嵌控制台读取 /v1/me。",
                "使用 refresh_token 换取新令牌。",
                "登出旧访问令牌并重放 /v1/me。",
                "使用构造的无效令牌访问受保护接口。",
            ],
            [
                "登录、身份读取和刷新返回 200。",
                "登出后的旧访问令牌返回 401。",
                "无效令牌返回 401，不进入业务接口。",
            ],
            cleanup_notes=["令牌只在内存中使用，场景结束即丢弃。"],
        )
    )

    def body(sc: Scenario) -> None:
        login = runner.request(
            "POST",
            f"{runner.gateway}/v1/auth/login",
            json_body={
                "tenant_id": TENANT,
                "username": "admin",
                "password": ADMIN_PASSWORD,
            },
        )
        sc.require("gateway login 200", login.status_code == 200, login.text[:300])
        login_body = login.json()
        access = str(login_body.get("access_token") or "")
        refresh = str(login_body.get("refresh_token") or "")
        headers = {"Authorization": f"Bearer {access}"}
        me_gateway = runner.request(
            "GET", f"{runner.gateway}/v1/me", headers=headers
        )
        sc.require(
            "gateway /v1/me 200",
            me_gateway.status_code == 200,
            me_gateway.text[:300],
        )
        me_code = runner.request("GET", "/api/me")
        sc.require(
            "learner /api/me 200",
            me_code.status_code == 200,
            me_code.text[:300],
        )
        refreshed = runner.request(
            "POST",
            f"{runner.gateway}/v1/auth/refresh",
            json_body={"refresh_token": refresh},
        )
        sc.require("refresh 200", refreshed.status_code == 200, refreshed.text[:300])
        refreshed_body = refreshed.json() if refreshed.is_success else {}
        new_access = str(refreshed_body.get("access_token") or access)
        logout = runner.request(
            "POST",
            f"{runner.gateway}/v1/auth/logout",
            json_body={},
            headers={"Authorization": f"Bearer {new_access}"},
        )
        sc.require("logout 200", logout.status_code == 200, logout.text[:300])
        stale = runner.request(
            "GET",
            f"{runner.gateway}/v1/me",
            headers={"Authorization": f"Bearer {new_access}"},
        )
        sc.require(
            "logged-out token rejected", stale.status_code == 401, stale.text[:300]
        )
        invalid = runner.request(
            "GET",
            f"{runner.gateway}/v1/me",
            headers={"Authorization": "Bearer eris21-invalid-token"},
        )
        sc.require("invalid token 401", invalid.status_code == 401, invalid.text[:300])
        sc.actual.append(f"管理员权限：{login_body.get('permissions')}")
        runner.capture_evidence(
            sc,
            "identity-lifecycle",
            "身份生命周期证据",
            {
                "login": response_summary(login),
                "me_gateway": response_summary(me_gateway),
                "me_learner": response_summary(me_code),
                "refresh": response_summary(refreshed),
                "logout": response_summary(logout),
                "stale": response_summary(stale),
                "invalid": response_summary(invalid),
            },
        )

    runner.run_scenario(s, body)
    return s


def account_state(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            4,
            "account-state",
            "身份与权限",
            "改密、停用、恢复与旧令牌失效",
            "用一次性用户验证账号状态变化能立即阻止旧令牌并允许恢复后的新登录。",
            ["管理员可创建用户和修改状态"],
            ["用户名/密码/标记全部使用 eris21- 前缀", "测试结束后删除一次性用户"],
            [
                "创建一次性学生用户并登录。",
                "修改密码并重放旧访问令牌。",
                "管理员停用账号并拒绝登录。",
                "管理员恢复账号并用新密码登录。",
                "删除一次性用户。",
            ],
            [
                "改密后旧令牌返回 401。",
                "停用后登录被拒绝。",
                "恢复后新密码可登录。",
            ],
            cleanup_notes=["通过 DELETE /v1/users/{id} 清理一次性用户。"],
        )
    )
    user_id = ""
    username = f"eris21-user-{uuid.uuid4().hex[:8]}"
    password = f"Eris21-{uuid.uuid4().hex[:8]}-A9!"
    new_password = f"Eris21-{uuid.uuid4().hex[:8]}-B9!"

    def body(sc: Scenario) -> None:
        nonlocal user_id
        created = runner.request(
            "POST",
            f"{runner.gateway}/v1/users",
            json_body={
                "username": username,
                "password": password,
                "roles": ["student"],
                "departments": ["eris21"],
            },
        )
        sc.require(
            "temporary user created", created.status_code == 200, created.text[:300]
        )
        if not created.is_success:
            return
        user_id = str((created.json().get("user") or {}).get("id") or "")
        login = runner.request(
            "POST",
            f"{runner.gateway}/v1/auth/login",
            json_body={
                "tenant_id": TENANT,
                "username": username,
                "password": password,
            },
        )
        sc.require(
            "temporary user login", login.status_code == 200, login.text[:300]
        )
        login_body = login.json() if login.is_success else {}
        access = str(login_body.get("access_token") or "")
        changed = runner.request(
            "POST",
            f"{runner.gateway}/v1/auth/change-password",
            json_body={"old_password": password, "new_password": new_password},
            headers={"Authorization": f"Bearer {access}"},
        )
        sc.require(
            "password change accepted",
            changed.status_code == 204,
            changed.text[:300],
        )
        stale = runner.request(
            "GET",
            f"{runner.gateway}/v1/me",
            headers={"Authorization": f"Bearer {access}"},
        )
        sc.require("old token invalid after password change", stale.status_code == 401)
        disabled = runner.request(
            "PATCH",
            f"{runner.gateway}/v1/users/{quote(user_id)}",
            json_body={"status": "disabled"},
        )
        sc.require(
            "temporary user disabled",
            disabled.status_code == 200,
            disabled.text[:300],
        )
        disabled_login = runner.request(
            "POST",
            f"{runner.gateway}/v1/auth/login",
            json_body={
                "tenant_id": TENANT,
                "username": username,
                "password": new_password,
            },
        )
        sc.require(
            "disabled login rejected",
            disabled_login.status_code in {401, 403},
            disabled_login.text[:300],
        )
        restored = runner.request(
            "PATCH",
            f"{runner.gateway}/v1/users/{quote(user_id)}",
            json_body={"status": "active"},
        )
        sc.require(
            "temporary user restored",
            restored.status_code == 200,
            restored.text[:300],
        )
        restored_login = runner.request(
            "POST",
            f"{runner.gateway}/v1/auth/login",
            json_body={
                "tenant_id": TENANT,
                "username": username,
                "password": new_password,
            },
        )
        sc.require("restored login succeeds", restored_login.status_code == 200)
        runner.capture_evidence(
            sc,
            "account-state",
            "账号状态与令牌失效证据",
            {
                "create": response_summary(created),
                "login": response_summary(login),
                "password_change": response_summary(changed),
                "stale_token": response_summary(stale),
                "disable": response_summary(disabled),
                "disabled_login": response_summary(disabled_login),
                "restore": response_summary(restored),
                "restored_login": response_summary(restored_login),
            },
        )

    try:
        runner.run_scenario(s, body)
    finally:
        if user_id:
            cleanup = runner.request(
                "DELETE", f"{runner.gateway}/v1/users/{quote(user_id)}"
            )
            s.cleanup_notes.append(
                f"用户清理 HTTP {cleanup.status_code}; id={user_id[:8]}…"
            )
    return s


def resume(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            5,
            "resume-profile-closure",
            "简历闭环",
            "上传、解析、任务进度、画像与能力证据",
            "从学习者入口上传真实文本简历，等待 NexusFlow 入库，再生成画像并读取能力证据。",
            ["身份、RAG、处理 worker 和模型能力可用"],
            ["唯一简历文件 eris21-resume-*.txt", "正文只含合成测试经历"],
            [
                "上传合成简历到 /api/resumes。",
                "轮询 index-status 直到成功或失败。",
                "触发异步画像并轮询任务。",
                "读取最新画像和简历版本详情。",
                "从画像页截图并删除简历。",
            ],
            [
                "上传和解析返回 200。",
                "NexusFlow 入库状态最终为 succeeded。",
                "画像任务完成，且画像包含技能或项目证据。",
                "删除后本地简历版本不再存在。",
            ],
            cleanup_notes=["删除上传的 eris21- 简历及其 NexusFlow 索引任务。"],
        )
    )
    resume_id = ""
    task_id = ""
    kb_id = ""
    profile_id = ""

    def body(sc: Scenario) -> None:
        nonlocal resume_id, task_id, kb_id, profile_id
        content = (
            "张启航\n高级软件工程师\n"
            "技能：Python、Go、PostgreSQL、Redis、Docker、FastAPI、React\n"
            "工作经历\n2021-2026 星河科技 后端工程师\n"
            "- 设计 PostgreSQL 与 Redis 驱动的订单服务，峰值每秒 1200 请求。\n"
            "- 将异步任务处理改为幂等消费，失败率从 1.8% 降至 0.2%。\n"
            "- 使用 Docker 和 GitHub Actions 建立可回滚发布流程。\n"
            "项目：可观测知识库，使用 FastAPI、Qdrant、OpenTelemetry 构建带引用检索。\n"
            f"测试标记：{MARKER}\n"
        ).encode("utf-8")
        uploaded = runner.request(
            "POST",
            "/api/resumes",
            files={
                "file": (
                    f"{MARKER}-resume.txt",
                    content,
                    "text/plain",
                )
            },
        )
        sc.require(
            "resume upload 200", uploaded.status_code == 200, uploaded.text[:300]
        )
        if not uploaded.is_success:
            return
        upload_body = uploaded.json()
        resume_id = str(upload_body.get("resume_id") or "")
        sc.require("resume id returned", bool(resume_id))
        index_status = runner.wait_json(
            f"/api/resumes/{quote(resume_id)}/index-status",
            lambda item: str(item.get("status") or "") in {"succeeded", "failed"},
            timeout_s=180,
        )
        task_id = str(index_status.get("task_id") or "")
        kb_id = str(index_status.get("kb_id") or "")
        sc.require(
            "resume indexed",
            index_status.get("status") == "succeeded",
            str(index_status),
        )
        sc.require("index task id returned", bool(task_id))
        profile_job = runner.request(
            "POST", f"/api/resumes/{quote(resume_id)}/profile/async"
        )
        sc.require(
            "profile job accepted",
            profile_job.status_code == 200,
            profile_job.text[:300],
        )
        job_id = (
            str(profile_job.json().get("job_id") or "")
            if profile_job.is_success
            else ""
        )
        profile_status = (
            runner.wait_json(
                f"/api/profile-jobs/{quote(job_id)}",
                lambda item: str(item.get("status") or "")
                in {"succeeded", "failed"},
                timeout_s=240,
            )
            if job_id
            else {}
        )
        sc.require(
            "profile job completed",
            profile_status.get("status") in {"succeeded", "completed"},
            str(profile_status.get("error") or profile_status)[:400],
        )
        profile = runner.request("GET", "/api/profiles/latest")
        sc.require(
            "latest profile 200", profile.status_code == 200, profile.text[:300]
        )
        profile_body = profile.json() if profile.is_success else {}
        profile_id = str(profile_body.get("id") or "")
        sc.require("profile id returned", bool(profile_id))
        evidence = runner.request("GET", "/api/evidence/summary")
        sc.require(
            "evidence summary 200", evidence.status_code == 200, evidence.text[:300]
        )
        version = runner.request("GET", f"/api/resumes/{quote(resume_id)}")
        sc.require(
            "resume version readable", version.status_code == 200, version.text[:300]
        )
        ui = runner.capture_ui(sc, "/profile", "profile-with-evidence", ready="body")
        sc.actual.append(
            f"简历 {resume_id[:8]}…，任务 {task_id[:8]}…，画像 {profile_id[:8]}…"
        )
        runner.capture_evidence(
            sc,
            "resume-profile-evidence",
            "简历、任务、画像与证据链",
            {
                "upload": response_summary(uploaded),
                "index_status": index_status,
                "profile_job": response_summary(profile_job),
                "profile_status": profile_status,
                "profile": response_summary(profile),
                "evidence": response_summary(evidence),
                "version": response_summary(version),
                "ui": ui,
            },
        )

    runner.run_scenario(s, body)
    # Scenarios 6 and 7 reuse this profile. The runner's final cleanup removes
    # both the disposable resume and its NexusFlow task.
    runner.cleanup_resume = {"resume_id": resume_id, "task_id": task_id, "kb_id": kb_id}
    return s


def career(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            6,
            "career-jd-interview-report",
            "求职闭环",
            "JD 对位、面试、报告和历史记录",
            "用一次性画像跑 JD 证据补齐、真实面试回合、诊断报告、历史与 Markdown 导出。",
            ["简历与画像场景已生成有效画像", "模型链路可用"],
            ["唯一 JD 来源标记 eris21-platform-engineer", "合成面试回答，不包含个人信息"],
            [
                "提交 JD 并核对证据和缺口。",
                "创建面试并提交一轮回答。",
                "提前结束面试生成会话快照。",
                "生成诊断报告并导出 Markdown。",
                "读取历史记录并截图。",
            ],
            [
                "JD 对位返回目标岗位、关键词和缺口。",
                "面试返回答题评分或下一题。",
                "报告引用面试 run，历史中可见且可导出 Markdown。",
            ],
            cleanup_notes=["删除本轮面试历史；简历与画像由简历场景清理。"],
        )
    )
    run_id = ""

    def body(sc: Scenario) -> None:
        nonlocal run_id
        profile = runner.request("GET", "/api/profiles/latest")
        if not profile.is_success:
            sc.blocked(
                "profile prerequisite",
                "no reusable profile is available; run the resume/profile scenario first",
            )
            return
        profile_id = str(profile.json().get("id") or "")
        jd_text = (
            "岗位：高级平台工程师\n"
            "职责：使用 Python 和 Go 构建 API；维护 PostgreSQL、Redis 与 Docker；"
            "落地 RAG、Agent 工作流、可观测性、安全发布和故障恢复。\n"
            f"来源标识：{MARKER}"
        )
        jd = runner.request(
            "POST",
            "/api/jd-match",
            json_body={"jd_text": jd_text, "target_role": "高级平台工程师"},
        )
        sc.require("JD match 200", jd.status_code == 200, jd.text[:300])
        jd_body = jd.json() if jd.is_success else {}
        sc.require(
            "JD keywords found",
            bool(jd_body.get("keywords")),
            str(jd_body)[:400],
        )
        created = runner.request(
            "POST",
            "/api/interviews",
            json_body={
                "profile_id": profile_id,
                "settings": {
                    "target_role": "高级平台工程师",
                        "years_experience": "5-10年",
                    "market": "国内",
                        "company_size": "大厂",
                        "direction": "后端",
                    "focus_gaps": [
                        item.get("name") for item in jd_body.get("gaps", [])[:3]
                    ],
                },
            },
        )
        sc.require(
            "interview create 200", created.status_code == 200, created.text[:400]
        )
        if not created.is_success:
            return
        created_body = created.json()
        run_id = str(created_body.get("run_id") or "")
        question = created_body.get("question") or {}
        answer = runner.request(
            "POST",
            f"/api/interviews/{quote(run_id)}/answers",
            json_body={
                "question_id": str(question.get("id") or ""),
                "answer": (
                    "我会先说明服务目标和失败边界，再用 PostgreSQL 保存权威状态、"
                    "Redis 承担共享限流和吊销检查，并通过幂等键防止重复任务。"
                    "上线前会验证跨副本一致性、降级行为和可观测告警。"
                ),
            },
        )
        sc.require(
            "interview answer evaluated",
            answer.status_code == 200,
            answer.text[:400],
        )
        finished = runner.request(
            "POST", f"/api/interviews/{quote(run_id)}/finish"
        )
        sc.require(
            "interview finish 200", finished.status_code == 200, finished.text[:300]
        )
        report = runner.request(
            "POST",
            "/api/reports/generate",
            json_body={"run_ids": [run_id]},
        )
        sc.require("report generated", report.status_code == 200, report.text[:400])
        report_body = report.json() if report.is_success else {}
        report_id = str(report_body.get("id") or "")
        markdown = (
            runner.request("GET", f"/api/reports/{quote(report_id)}/markdown")
            if report_id
            else None
        )
        if markdown is not None:
            sc.require(
                "report markdown exported",
                markdown.status_code == 200,
                markdown.text[:300],
            )
        history = runner.request("GET", "/api/history?limit=20&page=1")
        sc.require("history 200", history.status_code == 200, history.text[:300])
        if history.is_success:
            ids = {str(item.get("id")) for item in history.json().get("items", [])}
            sc.require(
                "interview appears in history",
                run_id in ids,
                str(sorted(ids)),
            )
        ui = runner.capture_ui(sc, "/report", "career-report", ready="body")
        runner.capture_evidence(
            sc,
            "jd-interview-report",
            "JD、面试、报告和历史证据",
            {
                "jd": response_summary(jd),
                "interview_create": response_summary(created),
                "answer": response_summary(answer),
                "finish": response_summary(finished),
                "report": response_summary(report),
                "markdown": response_summary(markdown)
                if markdown is not None
                else None,
                "history": response_summary(history),
                "ui": ui,
            },
        )

    try:
        runner.run_scenario(s, body)
    finally:
        if run_id:
            cleanup = runner.request("DELETE", f"/api/history/{quote(run_id)}")
            s.cleanup_notes.append(
                f"面试历史清理 HTTP {cleanup.status_code}。"
            )
    return s


def exam_report(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            7,
            "exam-mirror-history",
            "求职闭环",
            "笔试、镜试、练习、报告版本和历史归档",
            "验证客观题、练习判分、反向镜试、版本页和历史归档均可从真实数据进入。",
            ["已有可复用画像和最近报告"],
            ["合成镜试问题与练习数据", f"唯一标记：{MARKER}"],
            [
                "创建笔试并读取题目。",
                "生成练习题单并提交一题答案。",
                "执行镜试问答接口。",
                "读取历史、版本和归档页面。",
            ],
            [
                "笔试创建成功并返回题目。",
                "练习判分返回明确正确/错误与解析。",
                "镜试接口返回复盘卡片，历史与版本页可达。",
            ],
            cleanup_notes=["镜试卡片和本轮历史由账号隔离；可识别的记录执行删除。"],
        )
    )
    mirror_id = ""

    def body(sc: Scenario) -> None:
        nonlocal mirror_id
        profile = runner.request("GET", "/api/profiles/latest")
        if not profile.is_success:
            sc.blocked(
                "profile prerequisite",
                "no reusable profile is available; run the resume/profile scenario first",
            )
            return
        profile_id = str(profile.json().get("id") or "")
        exam = runner.request(
            "POST",
            "/api/exams",
            json_body={"profile_id": profile_id, "limit": 3},
        )
        sc.require("exam created", exam.status_code == 200, exam.text[:300])
        practice = runner.request(
            "POST",
            "/api/practice/paper",
            json_body={"limit": 10},
        )
        sc.require(
            "practice paper 200", practice.status_code == 200, practice.text[:300]
        )
        practice_body = practice.json() if practice.is_success else {}
        questions = practice_body.get("questions") or []
        sc.require("practice questions present", bool(questions))
        answer_result = None
        if questions:
            question = questions[0]
            options = question.get("options") or []
            sample = (
                options[0].get("key") or options[0].get("value")
                if options
                else "A"
            )
            answer_result = runner.request(
                "POST",
                "/api/practice/answer",
                json_body={
                    "session_id": practice_body.get("session_id"),
                    "question_id": question.get("id"),
                    "answer": sample,
                },
            )
            sc.require(
                "practice answer graded",
                answer_result.status_code == 200,
                answer_result.text[:300],
            )
        resume_versions = runner.request("GET", "/api/resumes?limit=20")
        sc.require("resume versions 200", resume_versions.status_code == 200)
        history = runner.request("GET", "/api/history?limit=20&page=1")
        sc.require("history 200", history.status_code == 200)
        resume_id = (
            str(resume_versions.json()[0].get("resume_id") or "")
            if resume_versions.is_success and resume_versions.json()
            else ""
        )
        mirror = runner.request(
            "POST",
            "/api/mirror/ask",
            json_body={
                "resume_id": resume_id,
                "question": f"{MARKER} 请追问平台故障时的权衡。",
            },
        )
        if mirror.status_code == 503:
            sc.blocked("mirror ask", mirror.text[:400])
        else:
            sc.require(
                "mirror ask 200", mirror.status_code == 200, mirror.text[:400]
            )
            if mirror.is_success:
                mirror_id = str(mirror.json().get("id") or "")
        for route, label in (
            ("/practice", "practice-with-evidence"),
            ("/versions", "resume-versions"),
            ("/archive", "archive-index"),
        ):
            runner.capture_ui(sc, route, label, ready="body")
        runner.capture_evidence(
            sc,
            "exam-practice-mirror",
            "笔试、练习与镜试证据",
            {
                "exam": response_summary(exam),
                "practice": response_summary(practice),
                "answer": response_summary(answer_result)
                if answer_result is not None
                else None,
                "mirror": response_summary(mirror),
                "versions": response_summary(resume_versions),
                "history": response_summary(history),
            },
        )

    try:
        runner.run_scenario(s, body)
    finally:
        if mirror_id:
            cleanup = runner.request(
                "DELETE", f"/api/mirror/cards/{quote(mirror_id)}"
            )
            s.cleanup_notes.append(f"镜试卡片清理 HTTP {cleanup.status_code}。")
    return s


def learning(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            8,
            "learning-and-sandbox",
            "学习闭环",
            "课程、练习、搜索、教练引用与代码沙箱",
            "验证学习内容、题库检索、教练 Agent 证据引用和隔离代码执行形成可核验闭环。",
            ["RAG 与沙箱服务可用", "管理员有 * 权限"],
            ["一次 Python 表达式执行", f"教练问题包含标记 {MARKER}"],
            [
                "读取课程列表和学习进度。",
                "生成练习并检索题库。",
                "运行教练 Agent 并检查引用轨迹。",
                "在沙箱执行 Python 并检查 stdout。",
                "打开学习、教练和沙箱页面截图。",
            ],
            [
                "课程、练习和题库返回真实记录。",
                "教练运行包含工具步骤及可用引用，失败时明确说明。",
                "沙箱输出 42 且没有宿主本地回退。",
            ],
            cleanup_notes=["课程和练习只读；沙箱临时目录由服务自动清理。"],
        )
    )
    coach_kb = "kb_sys_tutorials"
    coach_task_id = ""
    question_kb = "kb_sys_questions"
    question_task_id = ""

    def body(sc: Scenario) -> None:
        nonlocal coach_task_id, question_task_id
        courses = runner.request("GET", "/api/courses")
        sc.require("courses 200", courses.status_code == 200, courses.text[:300])
        progress = runner.request("GET", "/api/learn/progress")
        sc.require(
            "learn progress 200", progress.status_code == 200, progress.text[:300]
        )
        paper = runner.request(
            "POST", "/api/practice/paper", json_body={"limit": 10}
        )
        sc.require("practice paper 200", paper.status_code == 200, paper.text[:300])
        search = runner.request(
            "POST",
            "/api/search/questions",
            json_body={"query": "Redis PostgreSQL", "limit": 5},
        )
        sc.require(
            "question search 200", search.status_code == 200, search.text[:300]
        )
        uploaded, upload_body = runner.upload_markdown(
            coach_kb,
            MARKER,
            metadata={
                "source_type": "tutorial",
                "chapter_id": "eris21-learning",
                "section_id": "strict-failure",
                "title": "ERIS21 Redis failure semantics",
            },
        )
        coach_task_id = str(upload_body.get("task_id") or "")
        task = runner.wait_task(coach_task_id, coach_kb)
        sc.require(
            "coach evidence indexed",
            str(task.get("status") or "").upper() in {"COMPLETED", "INDEXED"},
            str(task)[:400],
        )
        question_upload, question_body = runner.upload_markdown(
            question_kb,
            f"{MARKER}-question",
            metadata={
                "source_type": "question",
                "question_id": f"{MARKER}-q1",
                "direction": "后端",
                "title": "ERIS21 Redis failure question",
            },
        )
        question_task_id = str(question_body.get("task_id") or "")
        question_task = runner.wait_task(question_task_id, question_kb)
        sc.require(
            "question evidence indexed",
            str(question_task.get("status") or "").upper()
            in {"COMPLETED", "INDEXED"},
            str(question_task)[:400],
        )
        coach = runner.request(
            "POST",
            "/api/coach/agent/run",
            json_body={
                "question": "如何验证 Redis 故障时身份校验和限流不会 fail-open？",
                "goal": "高级平台工程师",
            },
        )
        sc.require("coach agent 200", coach.status_code == 200, coach.text[:400])
        coach_body = coach.json() if coach.is_success else {}
        citations = coach_body.get("citations") or []
        steps = coach_body.get("steps") or []
        sc.require(
            "coach returned execution trace",
            bool(steps),
            str(coach_body)[:400],
        )
        sc.require(
            "coach returned evidence citations",
            bool(citations),
            str(coach_body)[:400],
        )
        sandbox = runner.request(
            "POST",
            "/api/sandbox/execute",
            json_body={
                "runtime": "python",
                "code": "print(6 * 7)\n",
                "timeout_seconds": 10,
            },
        )
        sc.require(
            "sandbox execute 200", sandbox.status_code == 200, sandbox.text[:400]
        )
        sc.require("sandbox stdout is 42", "42" in sandbox.text, sandbox.text[:400])
        for route, label in (
            ("/learn", "learning-catalog"),
            ("/coach", "coach-agent"),
            ("/sandbox", "sandbox-playground"),
        ):
            runner.capture_ui(sc, route, label, ready="body")
        runner.capture_evidence(
            sc,
            "learning-api-evidence",
            "学习、教练与沙箱证据",
            {
                "courses": response_summary(courses),
                "progress": response_summary(progress),
                "practice": response_summary(paper),
                "search": response_summary(search),
                "question_upload": response_summary(question_upload),
                "coach": response_summary(coach),
                "sandbox": response_summary(sandbox),
            },
        )

    try:
        runner.run_scenario(s, body)
    finally:
        if coach_task_id:
            cleanup = runner.request(
                "DELETE",
                f"{runner.gateway}/v1/tasks/{quote(coach_task_id)}?kb_id={quote(coach_kb)}",
            )
            s.cleanup_notes.append(
                f"教练证据任务清理 HTTP {cleanup.status_code}。"
            )
        if question_task_id:
            cleanup = runner.request(
                "DELETE",
                f"{runner.gateway}/v1/tasks/{quote(question_task_id)}?kb_id={quote(question_kb)}",
            )
            s.cleanup_notes.append(
                f"题库证据任务清理 HTTP {cleanup.status_code}。"
            )
    return s


def secondary_learning_surfaces(runner: Runner) -> Scenario:
    s = runner.add(
        Scenario(
            22,
            "secondary-learning-surfaces",
            "学习闭环",
            "评估、证据、修文、跃迁、先锋与国子监辅助入口",
            "验证学习者在主流程之外仍可实际读取评估、证据、跃迁档案、技术雷达和简历润色数据。",
            ["场景 5 已生成可复用画像与简历", "NexusFlow 与模型能力可用"],
            ["可复用 eris21- 合成简历", "只读评估/雷达数据", "一次性润色建议集"],
            [
                "读取模型评估与 token 使用汇总。",
                "读取能力证据与跃迁档案。",
                "读取先锋技术、任务、周报与学习清单。",
                "从场景 5 简历生成修文建议。",
                "打开评估、证据、修文、跃迁、先锋与国子监页面。",
            ],
            [
                "所有辅助 API 返回 200 且结构可解析。",
                "修文建议来自真实简历并返回一次性 polish_id。",
                "六个辅助页面均可在真实会话中打开。",
            ],
            cleanup_notes=["仅生成一次性内存建议集；简历由场景 5 的最终清理删除。"],
        )
    )

    def body(sc: Scenario) -> None:
        responses = {}
        for label, path in (
            ("eval summary", "/api/eval/summary?days=7"),
            ("eval token usage", "/api/eval/token-usage?days=7"),
            ("evidence summary", "/api/evidence/summary"),
            ("leap archive", "/api/leap-archive"),
            ("radar technologies", "/api/radar/techs?limit=5&page=1"),
            ("radar jobs", "/api/radar/jobs?limit=5&page=1"),
            ("radar latest run", "/api/radar/runs/latest"),
            ("radar weekly", "/api/radar/weekly"),
            ("radar watchlist", "/api/radar/watchlist"),
        ):
            response = runner.request("GET", path)
            responses[label] = response
            sc.require(
                f"{label} 200",
                response.status_code == 200,
                response.text[:400],
            )

        resumes = runner.request("GET", "/api/resumes?limit=1")
        sc.require(
            "reusable resume listed",
            resumes.status_code == 200,
            resumes.text[:300],
        )
        resume_items = resumes.json() if resumes.is_success else []
        resume_items = [
            item
            for item in resume_items
            if MARKER in str(item.get("file_name") or "")
        ]
        if not resume_items:
            sc.blocked(
                "polish prerequisite",
                "scenario 5 did not leave a reusable resume in this run",
            )
            return
        resume_id = str(resume_items[0].get("resume_id") or "")
        polish = runner.request(
            "POST",
            f"/api/resumes/{quote(resume_id)}/polish",
            json_body={},
        )
        responses["polish suggestions"] = polish
        sc.require(
            "polish suggestions 200",
            polish.status_code == 200
            and bool(polish.json().get("polish_id")),
            polish.text[:500],
        )
        leap_diagnose = runner.request("POST", "/api/leap-archive/diagnose")
        responses["leap diagnose"] = leap_diagnose
        sc.require(
            "leap diagnose 200",
            leap_diagnose.status_code == 200,
            leap_diagnose.text[:400],
        )

        for route, label in (
            ("/eval", "model-evaluation"),
            ("/evidence", "evidence-dashboard"),
            ("/polish", "resume-polish"),
            ("/leap", "leap-archive"),
            ("/pioneer", "technology-radar"),
            ("/guozijian", "radar-jobs"),
        ):
            runner.capture_ui(sc, route, label, ready="body")
        runner.capture_evidence(
            sc,
            "secondary-surfaces-evidence",
            "辅助学习入口 API 证据",
            {
                key: response_summary(value)
                for key, value in responses.items()
            },
        )

    runner.run_scenario(s, body)
    return s
