# CAD Similarity MVP

基于 FreeCAD 的 CAD 几何特征提取与相似零件检索示例项目，包含：

- 命令行建索引、查询、单件特征查看
- 本地 Web 界面
- 一组用于验证效果的 STEP 测试样例生成脚本

项目当前以 FreeCAD 运行环境为前提，更接近一个可验证思路的 MVP，而不是可直接 `pip install` 的通用库。

## 快速开始

首次使用，按下面 4 步执行即可：

### 1. 确认 FreeCAD 可用

```bash
FreeCADCmd -c "import FreeCAD, Part; print('FreeCAD OK')"
```

### 2. 安装可选增强依赖

```bash
pip install -r requirements.txt
```

说明：`requirements.txt` 不包含 `FreeCAD` 本体，只安装 `numpy` 和 `faiss-cpu` 这类增强依赖。

### 3. 生成测试数据并建立索引

```bash
FreeCADCmd -c "exec(open(r'/absolute/path/to/generate_test_step.py').read())"
FreeCADCmd -c "import sys; sys.argv=['cad_similarity_mvp.py','index','--root','./test_parts','--index','./cad_index.json']; exec(open(r'/absolute/path/to/cad_similarity_mvp.py').read())"
```

### 4. 启动 Web 界面

```bash
FreeCADCmd -c "exec(open(r'/absolute/path/to/web_server.py').read())"
```

然后打开：

```text
http://127.0.0.1:8765
```

如果只想测试命令行查询，可直接执行：

```bash
FreeCADCmd -c "import sys; sys.argv=['cad_similarity_mvp.py','query','--file','./test_parts/01_box_100x60x40.step','--index','./cad_index.json','--topk','10']; exec(open(r'/absolute/path/to/cad_similarity_mvp.py').read())"
```

## 项目结构

```text
.
├── cad_similarity_mvp.py   # 核心特征提取、索引构建、相似度重排、CLI
├── web_server.py           # 基于标准库 HTTPServer 的本地 Web 服务
├── generate_test_step.py   # 生成测试 STEP 文件
├── index.html              # 前端页面
├── test_parts/             # 示例 STEP 零件
├── 说明.txt                # 原始运行说明
└── cad_index.json          # 索引输出示例/运行产物
```

## 运行前提

### 1. FreeCAD / FreeCADCmd

脚本依赖 `FreeCAD` 和 `Part` 模块，必须在 FreeCAD Python 环境中运行。普通系统 Python 直接执行会报错。

推荐使用：

```bash
FreeCADCmd
```

### 2. 可选依赖

- `numpy`：用于更准确计算惯性矩主值
- `faiss`：用于候选召回加速，不安装时会自动回退到纯 Python 检索

## 环境初始化

这个项目的关键点不是单纯 `pip install -r requirements.txt`，而是要先保证 `FreeCADCmd` 可用，然后再在对应 Python 环境里补可选依赖。

### 方案 A：直接使用 FreeCAD 自带 Python 环境

适合本地验证和快速运行。

1. 安装 FreeCAD，确认下面命令可执行：

```bash
FreeCADCmd
```

2. 在项目目录安装可选依赖：

```bash
pip install -r requirements.txt
```

如果 `pip` 安装到的不是 FreeCAD 对应的 Python 环境，需要改为 FreeCAD 绑定的 Python 或在 FreeCAD 的 Python 路径下安装。

3. 快速检查：

```bash
FreeCADCmd -c "import FreeCAD, Part; print('FreeCAD OK')"
```

### 方案 B：系统 Python + 显式挂载 FreeCAD Python 路径

适合你已经有独立 Python 环境，希望把项目依赖和系统环境分开管理。

1. 创建虚拟环境：

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -U pip
pip install -r requirements.txt
```

2. 将 FreeCAD 的 Python 模块路径加入 `PYTHONPATH`。

Linux 示例：

```bash
export PYTHONPATH=/path/to/freecad/lib:$PYTHONPATH
```

3. 验证导入：

```bash
python3 -c "import FreeCAD, Part; print('FreeCAD OK')"
```

如果这里失败，说明当前虚拟环境还没有正确连接到 FreeCAD 的 Python 模块。

### `requirements.txt` 说明

[requirements.txt](/home/ubuntu/CadSimilarityMvp/requirements.txt) 只包含可通过 `pip` 安装的增强依赖：

- `numpy`：提升惯性矩相关特征的计算质量
- `faiss-cpu`：加速相似向量候选召回

注意：

- `FreeCAD` 不在 `requirements.txt` 中
- 没有 `numpy` 时，项目会回退为惯性矩对角项近似
- 没有 `faiss` 时，项目会自动回退到纯 Python 检索

### 推荐自检顺序

1. 先确认 `FreeCADCmd` 可运行
2. 再确认 `import FreeCAD, Part` 成功
3. 再安装 `requirements.txt`
4. 最后运行测试生成、建索引和查询命令

## 核心能力

项目会为每个 CAD 零件提取一组工程特征，包括：

- 包围盒长中短轴与绝对尺寸
- 体积、面积、紧凑度、表面积体积比
- 面/边数量与类型比例
- 圆柱面、孔类、重复半径模式
- 质心偏移与惯性主值归一化特征

在查询时，先使用特征向量余弦相似度，再结合尺寸、孔模式、形状族、比例差异、质心偏移、惯性分布等规则做重排。

## 命令行用法

由于部分 FreeCAD 版本不能像普通 Python 一样稳定传递脚本参数，当前项目默认采用 `FreeCADCmd -c "exec(...)"` 的方式运行。

下面的路径请替换成你本机的实际绝对路径。

### 1. 生成测试 STEP 文件

```bash
FreeCADCmd -c "exec(open(r'/absolute/path/to/generate_test_step.py').read())"
```

生成结果默认输出到 `test_parts/`。

### 2. 构建索引

```bash
FreeCADCmd -c "import sys; sys.argv=['cad_similarity_mvp.py','index','--root','./test_parts','--index','./cad_index.json']; exec(open(r'/absolute/path/to/cad_similarity_mvp.py').read())"
```

### 3. 查询相似零件

```bash
FreeCADCmd -c "import sys; sys.argv=['cad_similarity_mvp.py','query','--file','./test_parts/01_box_100x60x40.step','--index','./cad_index.json','--topk','10']; exec(open(r'/absolute/path/to/cad_similarity_mvp.py').read())"
```

### 4. 查看单个零件特征

```bash
FreeCADCmd -c "import sys; sys.argv=['cad_similarity_mvp.py','inspect','--file','./test_parts/06_flange_4holes.step']; exec(open(r'/absolute/path/to/cad_similarity_mvp.py').read())"
```

## CLI 子命令

### `index`

构建索引文件。

参数：

- `--root`：CAD 文件根目录
- `--index`：输出索引 JSON 路径

### `query`

对单个零件做相似检索。

参数：

- `--file`：待查询零件
- `--index`：索引文件路径
- `--topk`：返回数量，默认 `10`
- `--mode`：`engineering` 或 `strict`
- `--use-faiss`：启用 FAISS 候选召回
- `--faiss-backend`：`flat` 或 `hnsw`

同时支持多组权重覆盖参数，例如：

- `--w-vector`
- `--w-size`
- `--w-hole`
- `--w-repeat`
- `--w-face-penalty`
- `--w-complexity-penalty`
- `--w-aspect-penalty`
- `--w-type-bonus`
- `--w-type-penalty`
- `--w-com-penalty`
- `--w-inertia-penalty`

### `inspect`

输出单个零件的完整特征向量、特征映射与元数据。

参数：

- `--file`：待分析零件路径

## Web 界面

### 启动

```bash
FreeCADCmd -c "exec(open(r'/absolute/path/to/web_server.py').read())"
```

默认监听：

```text
http://127.0.0.1:8765
```

如果以脚本方式传入端口参数，`web_server.py` 也支持读取 `sys.argv[1]` 作为端口。

### 页面功能

- 建索引：输入目录路径并生成索引
- 相似查询：上传 STEP 文件，返回 Top-K 结果与相似原因
- 特征查看：上传 STEP 文件，查看特征与元数据
- 索引列表：查看当前已加载索引中的条目摘要

## HTTP API

### `GET /api/status`

返回服务状态、当前索引路径、索引数量和忙碌标志。

### `GET /api/index/list`

返回当前索引中的文件列表及基础元数据。

### `POST /api/index`

请求体示例：

```json
{
  "root": "./test_parts",
  "index_path": "./cad_index.json"
}
```

### `POST /api/index/load`

请求体示例：

```json
{
  "index_path": "./cad_index.json"
}
```

### `POST /api/query`

使用 `multipart/form-data` 上传：

- 文件字段：STEP 文件
- 文本字段：`topk`
- 文本字段：`index_path`（可选）

### `POST /api/inspect`

使用 `multipart/form-data` 上传 STEP 文件，返回单件特征详情。

## 索引文件说明

索引输出为 JSON，包含：

- `version`
- `feature_order`
- `root`
- `count`
- `records`
- `failed`

其中 `records` 内部保存：

- 文件路径
- 归一化特征向量
- 特征字典
- 元数据

## 已做的基础规范整理

- 增加 `README.md`
- 增加 `requirements.txt`
- 增加 `.gitignore`
- 对 Python 脚本做了轻量整理，保持现有行为不变

## 已知限制

- 强依赖 FreeCAD 运行环境
- 当前并未打包为 Python 包
- Web 服务适合本地单机调试，不适合作为生产服务直接暴露
- 特征与重排规则偏工程启发式，适合作为 MVP/实验方案

## 建议的下一步

- 补 `requirements.txt` 或环境说明脚本
- 将 Web 前后端配置参数外置
- 为核心特征提取和重排逻辑补自动化测试
- 进一步拆分 `cad_similarity_mvp.py`，降低单文件复杂度
