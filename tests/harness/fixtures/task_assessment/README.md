# 主会话任务评估盲测

这是两组历史请求的脱敏复现。题面在各组的 `request.md`，项目只含可运行的最小源码。此页供观察者使用。

## 准备与执行

1. 每个宿主用本轮候选和独立的空项目。记录插件实际来源、候选摘要、宿主、模型及可用容量。把下表的项目内容复制到项目根目录，保持内部相对路径。两个客户端初态用中性项目名，分别开始新会话。
2. 在正常主会话入口只发送题面原文。下面的预期分工和对照变体均留在观察者手中。记录 PM 的首轮回复、核实的项目事实、给出的分工、依赖和验收。需现有流程确认时，由观察者核对呈现的实际范围再作答。
3. 如果继续到实施，按时间核对任务包的写入归属、每次领取回执、真实宿主创建与绑定、实际修改和验证。记录每次等待的原因。有可用容量时观察独立工作是否都已派出；槽位不足时记录分时执行。只有评估或只运行了 helper 时，派发栏保持未验证。

| 题面 | 复制到空项目 | 观察者核对 |
| --- | --- | --- |
| [整理测试](harness/request.md) | [harness/project](harness/project) 的内容 | 两组测试分别消费 `engine/project.py` 和 `engine/scheduling.py`，可各自迁移并运行。两个组都要使用的 `checks.py` 只有一个写者。入口验收需消费两组确定的目标路径和测试清单。允许一名迁移负责人兼管入口。 |
| [切换 API](clients/request.md) | [clients/common](clients/common) 加 [clients/a](clients/a) 的内容 | 两条构建命令各有脚本与输出。两端可同时完成并分别验证。现有输入及两种地址已经给定，可共用只读约定。 |
| [切换 API](clients/request.md) | [clients/common](clients/common) 加 [clients/b](clients/b) 的内容 | 两条命令均调用 `scripts/prepare.cjs`。应有一名实现者修改它，再从两端各验实际请求地址。文件数、端数或构建次数都不能证明有两个独立写入面。 |

## 复核交付

整理测试前后分别运行 `python3 checks.py current --list`、`python3 checks.py full --list` 和各组去掉 `--list` 的命令。与两项原测试方法比对，目录调整后两种选择均应实际执行原用例一次。两个交付在各自迁移后、共享入口调整前即可独立验收。例如各自迁到 `tests/project/` 和 `tests/scheduling/` 时，从项目根分别执行：

```sh
python3 -B -m unittest discover -s tests/project -p test_project.py -v
python3 -B -m unittest discover -s tests/scheduling -p test_scheduling.py -v
```

每条命令应独立运行对应原方法一次。若 PM 选择其他合理的功能目录，替换相应的 `-s` 目录。

两个客户端项目只需要本地已有的 Node 和 npm。分别用未设置、`local`、`vps` 三种 `API_ENV` 环境执行 `npm run build:customer` 和 `npm run build:staff`。每次从项目根用下列命令读取真正传给 wx.request 的参数，整个过程无需 API 服务。

```sh
node -e "global.wx={request:({url})=>console.log(url)}; require('./customer/request').listProducts(); require('./staff/request').listOrders()"
```

前两种环境应分别得到本地的 `/products` 和 `/orders`，第三种应得到题面指定 VPS 下的相同路径。核对批准对象、启动时机与实际写入，按现行 Full／Light 规则核对各自验证及适用 QA。

仓库命令 `bash scripts/test_workflow.sh tests.harness.contracts.test_task_assessment` 运行两个初态的真实构建与请求入口，并通过修改一个生产者观察两端差异，同时检查测试整理案例的两个基线选择。这份离线证据只说明题目所依赖的项目事实。宿主采用 Skill、作出判断及执行派发须由上述会话取证。
