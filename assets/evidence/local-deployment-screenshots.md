# 本地单节点部署走查截图来源记录

六张截图由 2026-12-08 的本地单节点实跑产生，用于
`docs/local-deployment-walkthrough.md` 的部署与验收说明。截取方式为 Playwright
Chromium，视口 `1440x1000`，语言 `zh-CN`，目标为本机真实运行的融合栈入口
`http://127.0.0.1:8080`。没有使用设计稿、历史截图、mock 页面或手工拼接结果。

## 文件与哈希

| 仓库路径 | 页面 | SHA-256 |
| --- | --- | --- |
| `docs/assets/local-deployment/01-health-endpoint.png` | `/health` | `205956d0bd1ef56e8d493824f8739c856d0843312f47ee0e2315233833dceb90` |
| `docs/assets/local-deployment/02-login-page.png` | `/` | `34eacecd4c212dbabe62ddd5294f696beee05815c2875e1aced2ac3d8f19985e` |
| `docs/assets/local-deployment/03-workbench-after-login.png` | `/` | `d0e509e3819287050d7f2fabde6add1dccf3d485917b7ead37e16f37ad5a6665` |
| `docs/assets/local-deployment/04-learner-profile.png` | `/profile` | `edc6e95375cb3a78676efe8654355767329834b138071dabcb849e1a63d0bac5` |
| `docs/assets/local-deployment/05-embedded-console.png` | `/admin/engine/` | `a36d5437064670bb3944547b9df9c9863f61a90f45b67589c782fcd07fbfb2eb` |
| `docs/assets/local-deployment/06-console-users.png` | `/admin/engine/users` | `787e33625f281cb4ba906c28a284b8b4c5010009786c2904f62e02c6296bcfba` |

## 内容边界

- 截图只包含本轮真实页面与真实响应；登录页在填写凭据之前截取，密码字段未出现。
- 截图中不包含密码、令牌、API Key、连接串或私钥。
- 概览页显示的组件降级状态（对话模型、文档解析、代码沙箱、向量索引）是本轮实测
  结果，不代表生产配置；真实与降级的完整列表见走查文档。
- 概览页"知识库用量"面板列出的三个知识库是本次走查创建并已删除的一次性库；删除
  后用量台账仍保留其计数，该行为已在走查文档中记录。
- 截图不证明生产容量、公网 DNS/TLS、外部模型吞吐或多可用区容灾。

## 权利与许可

截图为项目自制的运行时观测记录，覆盖在根目录 MIT 许可下的第一方材料
（`LicenseRef-Ascent-First-Party`），不包含第三方创作素材、模型权重或受限媒体。
