# 从单个 PostgreSQL 备份恢复 MKB

适用于带有 `mkb_portable_release` 标记的 PostgreSQL 16 + pgvector 自定义格式备份。
普通的旧 file 库 dump 缺少对象内容，需要先在持有原始文件的机器上完成迁移。
只导入来自可信渠道的备份。备份中包含论文、答案、Trace 和可执行脚本，应按私有科研数据保管。

## 新机器

在与备份配套的 Git 版本根目录执行。需要 Docker Compose、Python 3.12、Node.js 22 和 npm。
macOS 使用 python-magic 时还需安装 libmagic。

```bash
make bootstrap BOOTSTRAP_PYTHON=python3.12
```

在新建的 `.env` 填本机设置。为 PostgreSQL 生成独立的随机密码，建议使用十六进制字符串。
以下使用用户 mkb、初始数据库 mkb 和独立的恢复目标 mkb_restored。
若使用不同账户，下面的命令也需要同步更改。

```dotenv
MKB_DEPLOYMENT_MODE=local
MKB_PG_HOST=127.0.0.1
MKB_PG_PORT=5432
MKB_PG_USER=mkb
MKB_PG_DATABASE=mkb
MKB_OBJECT_STORE_BACKEND=sql
MKB_RUNTIME_STORAGE=postgres
MKB_ALLOW_UPLOADED_PYTHON=false
MKB_POSTGRES_IMAGE=pgvector/pgvector:pg16
```

设置 `MKB_PG_PASSWORD` 后启动数据库，暂不启动 API。若已有同名 Compose 项目，
请在新目录使用独立的 `COMPOSE_PROJECT_NAME` 和空闲端口。下面的恢复命令会新建数据库，
同名库存在即退出，不会清空、覆盖或重用。请预留足够的数据库卷、WAL 和宿主机空间。

```bash
make up
container=$(docker compose ps -q postgres)
bash scripts/portable_snapshot.sh restore "$container" mkb mkb_restored /absolute/path/to/private.dump
```

只需一个 .dump。若同目录有同名 .dump.sha256，脚本会在建库前自动核对；
只有 .dump 时请将输出的 SHA-256 与原机记录比较。导入使用单一事务，
失败后可能留有空库，请用新的库名重试。

恢复完成后，将 `.env` 的 `MKB_PG_DATABASE` 改为 `mkb_restored`，保留 SQL 和 postgres 两项。
从仓库根目录运行以下检查。第二条仅用于含正式矿化 v27 的库。

```bash
.venv/bin/python scripts/portable_db.py verify --target mkb_restored
.venv/bin/python scripts/mineral_v27.py --check-installed
make dev
```

前端 http://127.0.0.1:5173 ，API http://127.0.0.1:8503/docs 。
检查 Project 原文、处理后正文、Space、Projection、两个 Bench 的已发布版本和已有成绩、
Trace 及费用。核对时区分全库行数、页面过滤后的可见项目和分页条数。无需重新创建题集或导入 GT。

历史浏览无需模型密钥。发起新任务前，在本地配置 `LLM_API_BASE`、`LLM_API_KEY`、
`MKB_EXTRACTION_MODEL`、`MKB_VISION_MODEL`。使用 MinerU 云服务时再设置
`MKB_PDF_BACKEND=mineru_api` 和 `MKB_MINERU_API_TOKEN`。如有界面配置覆盖，请也检查本机运行设置。
矿化后处理会执行注册的 Python。只在受信任的本地环境核对脚本来源后显式开启
`MKB_ALLOW_UPLOADED_PYTHON=true` 并重启，启用范围包括所有已注册脚本。生产模式禁止此设置。
历史结果可还原，新的模型调用受服务版本、参数及随机性影响。

## 再次备份

结束写入任务、停止 API，保持数据库容器运行。先核实当前数据库、用户名和容器。
保存到仓库以外的私有路径。下例针对上面的恢复库。

```bash
.venv/bin/python scripts/portable_db.py verify --target mkb_restored
bash scripts/portable_snapshot.sh backup "$(docker compose ps -q postgres)" mkb mkb_restored /absolute/path/to/new.dump
```

脚本拒绝覆盖已有文件。对重要备份，在独立容器恢复并再次执行 verify。
数据库包含业务表、原始和处理后对象、Bench 冻结资料和结果、注册脚本、已迁移的 Trace 与费用。
Web 启动自动识别迁移标记。非 Web 进程须设置 `MKB_RUNTIME_STORAGE=postgres`，避免本地另记账。
新增上传完成入库后从 SQL 读取，处理缓存及上传临时目录可与原机不同。
本机密钥、模型缓存、个人浏览器、未入库的目录、外部研究文件和运行设置不随库分发。
含外部自定义 Skill 的库会被备份工具拒绝，需先单独处理其文件依赖。
历史 source_path 保留来源信息，重新扫描原始外部目录需另行指定有效路径。
可选恢复导入时的历史文件镜像到一个不存在的目录，不会修改数据库或自动重绑路径。

```bash
.venv/bin/python scripts/portable_db.py export-files --target mkb_restored --kind uploads --output /absolute/path/to/new-folder
```

## 仅旧 file 环境的一次性迁移

在旧机保留原库和所有文件，暂停写入。先将业务库复制到同一实例的全新库，
在仓库根目录保留原 file 配置、Trace 和 SQLite 账本路径，检查脚本路径可读。
仅对新库依次运行 `scripts/portable_db.py objects --target NEW_DB`、
`scripts/portable_db.py runtime --target NEW_DB` 和 `scripts/portable_db.py verify --target NEW_DB`。
runtime 可选 `--legacy-trace-dir` 保存历史文件，`--additional-trace-dir` 补入与运行 ID 关联的其他记录。
对象导入按哈希断点续传，发现同键不同内容即停。核对业务表、文件与运行记录后再切换配置并备份。
普通恢复无需执行 objects 和 runtime，也不使用旧 tar 包解包脚本。
