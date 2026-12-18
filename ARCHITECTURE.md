# AI Hub 结构

启动入口为 aihub.py。hub/server.py 提供本地 HTTP 路由，hub/pages.py 在启动时读取 web/ 每页的 HTML、CSS 和 JS，替换两个模板标记。修改后重启生效。

| 模块 | 职责 |
| --- | --- |
| core、storage | 端口、根目录、系统命令、JSON 原子替换 |
| projects、safety | 进程、端口、身份核验、排他移动 |
| environment、github | 环境检测、扫描、仓库导入 |
| analysis、verification | 识别与试运行 |
| models、cli、chat、tools | 模型、工具绑定、对话、环境工具 |
| assets、accounting | 资产发现、索引、去重、分类汇总 |
| cleanup、snapshots | 废纸篓操作、审计、历史对比 |

## 资产字段

扫描按真实路径从深到浅处理，同深度按路径排序。单次扫描中按设备号和 inode 唯一归属。忽略和分类筛选不重新分配归属。目录内部不跟随符号链接。

- total_size 表示资产自身包含子资产的逻辑字节数。不能跨行相加。
- size 和 file_count 表示去重后归给该行的逻辑大小和文件数。汇总、排行、快照使用这一口径。
- exclusive_size 与 shared_size 分别记录独占和共享部分。多硬链接或多项目引用按共享处理。
- allocated_size 取已归属文件的 st_blocks × 512。reclaimable_size 仅估算完整扫描、无嵌套且符合建议等级的独占分配量。APFS 克隆、快照和废纸篓会影响实际释放。
- scan_state 可为 complete、partial、failed 或 virtual。每项默认限制 2 万文件、10 秒，部分结果不能清理。没有该字段的历史记录按旧口径展示。

## 验证

在 macOS 运行 python3 -m unittest discover -v。进程测试需要 ps 能看到测试创建的 sleep 进程。模拟废纸篓在临时目录。页面测试在内存中调用 HTTP 处理器，不占用本机端口。
