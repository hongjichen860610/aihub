# AI Hub 结构

启动入口为 aihub.py。hub/server.py 提供本地 HTTP 路由，hub/pages.py 在启动时读取 web/ 每页的 HTML、CSS 和 JS，替换两个模板标记。修改后重启生效。

| 模块 | 职责 |
| --- | --- |
| core、storage、database | 端口、根目录、系统命令、SQLite 与 JSON 兼容层 |
| projects、safety | 进程、端口、身份核验、排他移动 |
| environment、github | 环境检测、扫描、仓库导入 |
| analysis、verification | 识别与试运行 |
| models、cli、chat、tools | 模型、工具绑定、对话、环境工具 |
| assets、accounting | 资产发现、索引、去重、分类汇总 |
| cleanup、snapshots | 废纸篓操作、审计、历史对比 |

## v1.5.1 供应商与协议

沿用 models.json 镜像及账号 ID。alias 和 kind 用于区分同一 vendor 下的账号，endpoints 按协议保存根地址。protocol 及 base_url 保留默认协议与地址，旧数据在读取时映射，只有保存才写入扩展字段。回退到 v1.5.0 前请切回旧版支持的协议，旧版不识别 Responses、别名及附加端点。

hub/protocols.py 统一构造对话及验证请求，禁止带密钥跟随重定向。POST /api/models/test 仅在 probe 为 true 时实际生成文本，否则只查询模型列表。checks 按协议保留最近一次已保存配置的验证摘要。网络调用结束后加锁复核账号和密钥修订号，避免覆盖并发编辑。总览与列表共用 account_alerts，不在轮询时验证或查询余额。

## v1.5 Agent 管理

`hub/agents.py` 提供检测目录及 `GET /api/agents`。页面可见时每分钟刷新。按常用应用目录、服务 PATH 和已知命令位置查找，通过应用元数据、版本路径或 npm 包信息推断版本，不执行候选命令。进程按 ps 的 comm 匹配，不返回命令参数。配置展示路径及修改时间。Claude Code 额外复用绑定差异和 shell 变量检查，只返回冲突字段名及来源。项目关联复用 linked_tools。

`POST /api/agents/management` 在 CLI_LOCK 内保存 claude_management，沿用 SQLite 与 clis.json 镜像。缺省为 aihub，external 暂停绑定且保留备份。回退到 v1.4 时旧版会忽略此字段，原绑定可能重新生效，外部管理保护随之失效。`POST /api/agents/open-switch` 只打开检测到的 CC Switch.app，不接受用户指定路径。

## v1.4 资源关联

GET /api/resources 在 hub/resources.py 汇总已登记项目。运行时按类型归类，声明与本机默认版本比较。依赖按常用子目录真实路径归并，大小来自索引。进程来源区分托管进程组和监听进程工作目录。页面不调用模型或执行项目命令。

POST /api/resources/tool 接收 project、tool 与布尔值 enabled。使用项目锁修改可选的 linked_tools 字段，通过已有 SQLite 与 JSON 镜像持久化。解除最后一个关联后移除字段。无数据库结构变更。

## v1.3 总览与搜索

hub/dashboard.py 复用项目与资产探测缓存，读取账号元数据及工具配置，不调用外部模型。web/nav.html、web/search.css 和 web/search.js 由 pages.py 注入各页。打开搜索时加载一次允许展示的字段，键入时由本页筛选。资源链接只指向本机页面，通过 URL 参数定位。

## 资产字段

扫描按真实路径从深到浅处理，同深度按路径排序。单次扫描中按设备号和 inode 唯一归属。忽略和分类筛选不重新分配归属。目录内部不跟随符号链接。

- total_size 表示资产自身包含子资产的逻辑字节数。不能跨行相加。
- size 和 file_count 表示去重后归给该行的逻辑大小和文件数。汇总、排行、快照使用这一口径。
- exclusive_size 与 shared_size 分别记录独占和共享部分。多硬链接或多项目引用按共享处理。
- allocated_size 取已归属文件的 st_blocks × 512。reclaimable_size 仅估算完整扫描、无嵌套且符合建议等级的独占分配量。APFS 克隆、快照和废纸篓会影响实际释放。
- scan_state 可为 complete、partial、failed 或 virtual。每项默认限制 2 万文件、10 秒，部分结果不能清理。没有该字段的历史记录按旧口径展示。

## v1.2 数据与刷新

服务绑定端口后由 storage.initialize 迁移九类本地 JSON。database 使用 SQLite 标准库、WAL 和单连接锁。documents 按文件名保存 JSON 文档及镜像摘要，scan_history 保存最近 100 次扫描汇总，initial_backup 保存首次迁移原文。快照仍是独立 JSON。schema 版本由 PRAGMA user_version 管理。

每次启动以有效的 JSON 镜像为交接依据。写事务中先更新数据库，再原子替换镜像，最后提交。镜像写入失败时 SQLite 回滚。两个存储无法跨介质原子提交，镜像替换后中断时下次启动按摘要重新导入。运行中禁止其他程序同时修改这些 JSON。按业务加锁保护读改写，余额请求结束后重新核对账号。配置、备注和索引分别保存。

status_cache 为项目、工具、环境、资产分别缓存 1.5、5、10、5 秒。保存数据或 POST 返回时失效。web/polling.js 在同一页面合并重叠的刷新。资产扫描仍逐文件核验，不复用上次目录大小。

## 验证

在 macOS 运行 python3 -m unittest discover -v。进程测试需要 ps 能看到测试创建的 sleep 进程。模拟废纸篓在临时目录。页面测试在内存中调用 HTTP 处理器，不占用本机端口。

用 `python3 tests/smoke_server.py` 在临时目录运行回环 HTTP 验证。用 `node tests/polling.test.js` 验证轮询合并和后台暂停。
