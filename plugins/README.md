# 插件（plugins）

本文记录已实现的进程内 Python 插件接口，仅适用于可信代码。可上架的 JSON 主题和消息动作见[扩展中心](../docs/extensions/README.md)。

TmuxWeb 的插件是「一个目录 + 一段 Python」，在服务进程内运行，用来加**功能接口**，而不是改核心。
第一个搬进去的是**跨服务器通信（relay）**：它的四个 HTTP 端点现在就在 `plugins/relay/`，关掉这个插件，
这些端点就不存在了——这正是插件系统的意义：功能可以整个不要。

```
plugins/
  relay/          # 跨服务器 agent 通信（默认启用，第一方）
    plugin.toml
    plugin.py
  agent/          # WebSocket Transport 节点连接（默认启用，第一方）
```

## 写一个插件

1. 建目录 `plugins/<名字>/`，`plugin.toml`：

   ```toml
   name = "my-thing"          # 必须和目录名一致
   display_name = "My Plugin"   # 可选，设置中显示的名字
   version = "1.0.0"
   api = 1                     # 编写时对应的插件 API 版本
   entry = "plugin.py"
   description = "一句话说明，会出现在 /api/plugins"
   default_enabled = false     # 只有第一方插件才设为 true
   permissions = ["ui", "mcp", "assets"]   # 只声明你要用的；见下
   ```

2. `plugin.py` 里给一个 `Plugin` 子类，类名随意（也可以导出一个叫 `PLUGIN` 的实例/类）：

   ```python
   from fastapi import Request
   from plugin_api import Plugin

   class MyThing(Plugin):
       def setup(self, ctx):
           @ctx.app.get("/api/my-thing/ping")
           async def ping(request: Request):          # 记得标注类型，否则会被当成查询参数
               ctx.require_auth(request)          # 一定要调，插件有完整权限
               return {"ok": True}
   ```

3. 启用：`TMUX_WEB_PLUGINS=my-thing`（见下），重启服务。`GET /api/plugins` 能看到它的状态。

可用的东西（`ctx`）：

| 字段 | 说明 |
|---|---|
| `ctx.app` | FastAPI 应用，直接挂路由 |
| `ctx.require_auth(request)` | 与控制台相同的会话校验 |
| `ctx.config` | 本目录 `config.json` + `TMUX_WEB_PLUGIN_<NAME>_CONFIG`（JSON）合并结果 |
| `ctx.data_dir` | 本插件可写目录（自动创建） |
| `ctx.log` | 带插件名前缀的 logger |
| `ctx.spawn(coroutine)` | 启用后创建可取消的后台读取任务，停用或关闭时取消 |
| `ctx.storage(key)` | 读取命名空间内的 JSON 对象与 revision。带 revision 和 value 更新，value 为 None 时删除，保留版本号防止过期写入。最多 128 个键，每个 32 KiB，不存密钥 |
| `ctx.on_shutdown(fn)` | 注册退出钩子 |
| `ctx.services` | 核心能力：`tmux` / `tmux_error` / `remote_hosts` / `home_store` / `relay_log` / `relay_ask` / `relay_target` / `collect_pane_states` |

`ctx.services` 之外的任何内部实现都可能变动——插件只应该依赖上面这张表。

## 在设置面板里开关（推荐）

设置 → 插件：每个插件一行（名称、版本、描述、错误），右侧开关即时生效，状态存在仓库根的 `plugins.json`
（0600，已 gitignore）：

- **关掉**后模块仍在进程中。宿主在匹配路由后检查启用状态，参数路由也受保护。已有 WebSocket 和通过 ctx.spawn 创建的读取任务会取消。已发出的外部操作需要单独追踪回执。
- **打开**：如果是第一次打开，会当场 import + `setup()` 并挂上路由。
- 面板里的选择**优先于** `TMUX_WEB_PLUGINS`。

## 用环境变量启用与关闭

`TMUX_WEB_PLUGINS` 环境变量（放 `.env` 里）：

| 值 | 含义 |
|---|---|
| 不设 / 空 | 只加载仓库内允许默认启用且 `default_enabled = true` 的第一方插件（当前包括 agent、dsh、muse、relay、translate） |
| `all` | 加载磁盘上所有插件 |
| `a,b` | **只**加载这两个（不含第一方默认；要连 relay 一起就写 `relay,a` 或 `all`） |
| `all,-a` | 除 a 以外全部 |
| `none` | 一个都不加载 |

插件是**进程内代码**，权限和你启动服务的用户一样。默认加载只认内置路径及模块名。明确启用和 all 都会执行目录中的 Python 代码。请勿将来源未验证的目录复制到 `plugins/`。

## 出错了怎么办

- 加载器会记录导入与 setup 异常，可从日志和 `GET /api/plugins` 的 `error` 字段查看。setup 失败会恢复路由、工具、按钮和传输注册，并运行清理钩子。插件自行发出的外部操作无法自动撤销。
- 启动日志：`plugins` 子 logger，形如 `plugin relay 1.0.0 loaded`。

## 插件能往界面 / MCP 里加东西

| 调用 | 效果 |
|---|---|
| `ctx.add_sidebar_button("示例", "/plugin-assets/my-thing/index.html", icon="plug")` | 控制台/主页/多窗口侧栏多一个图标按钮（开关插件即时增删） |
| `ctx.add_mcp_tool("名字", "说明", {"type":"object",...}, handler)` | 出现在 `/mcp` 的 `tools/list`，可被 agent 调用；`handler(dict)` 可以返回 dict 或 awaitable |
| `ctx.static_url` | 本插件 `static/` 的地址（`/plugin-assets/<名字>`，需登录；拒绝 `..` 越界） |

这三样都只在插件启用时可见：关掉插件，按钮消失、工具从 `tools/list` 里消失、静态文件 404。

## 权限与隔离

`permissions` 目前能强制的是三个「对外暴露」的能力，**没声明就用不了**（用了会加载失败并在 `/api/plugins`
里报错）：

| 权限 | 允许什么 |
|---|---|
| `ui` | `ctx.add_sidebar_button()` 往侧栏加按钮 |
| `mcp` | `ctx.add_mcp_tool()` 往 `/mcp` 注册工具 |
| `assets` | 通过 `/plugin-assets/<名字>/` 提供 `static/` 里的文件 |

**做不到的部分要说清楚**：插件和主进程在同一个 Python 解释器里，`permissions` 挡不住它直接
`open()` 读文件、`socket` 连外网、`subprocess` 起进程——声明只是「它需要什么」的可见记录，不是内核级沙箱。

所以在信任边界上：

1. **只安装审查过的可信代码**。插件目录只能由可信维护者写入。
2. 同一进程里的插件可以接触宿主的数据和凭证，整个服务一起放入容器也不能隔离二者。
3. 隔离运行与逐次授权尚未实现，市场只接受声明式清单，详见[扩展中心](../docs/extensions/README.md)。

## 两个容易踩的坑

1. **处理函数的参数要有类型注解**：`async def ping(request: Request)` —— 写成 `async def ping(request)`
   会被 FastAPI 当成必填的查询参数，请求直接 422。
2. **别在插件模块顶部写 `from __future__ import annotations` 再从函数里局部导入模型**：注解会变成字符串，
   FastAPI 用模块全局去解析，局部名字找不到，同样变 422。要么把模型放在模块级导入，要么别用 future 注解。
