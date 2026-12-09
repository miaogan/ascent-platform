# 隔离租户专属资料

本文只存在于 `demo_other` 租户，用于验证租户隔离。

隔离测试标记是 `TENANT-ONLY-NEBULA-731`。主租户无论使用 JWT、API Key 还是搜索过滤器，都不能召回本文。

允许访问本文的账号是 `demo-other-admin`，所属租户是 `demo_other`。该账号不得出现在主租户搜索结果或审计查询中。
