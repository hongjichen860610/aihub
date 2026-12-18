# AI Hub 开发约定

- 从确认过的 main 基线创建 codex/ 迭代分支。按可回退的功能提交，提交前检查 git diff --cached，排除真实配置、日志、索引、上传和备份。
- 版本以 hub/__init__.py 的 __version__ 为准。采用语义化版本，候选版用 X.Y.Z-rc.N。更新 CHANGELOG.md，正式发布时再创建对应 vX.Y.Z 标签。
- 保留 python3 aihub.py 入口和 Python 3.9+ 标准库运行环境。后端职责见 ARCHITECTURE.md。页面源文件在 web/，不提交拼接产物。
- 保持现有 API 和本机数据路径兼容。改变字段含义时说明旧数据的读取、迁移和回退方式。密钥只用系统钥匙串。
- 停止服务必须验证所属关系。清理前验证身份，恢复时拒绝覆盖。涉及副作用的测试只用临时目录、测试子进程或模拟对象。
- 提交前运行 python3 -m unittest discover -v 和 git diff --check。修改前端时用 node --check 检查对应脚本。Node 仅为开发检查工具。
