# 审查基线与使用顺序

1. 请从 main 分支的 docs/external-review/ 先读取三份材料，再单独检出下方代码基线。该历史提交不含评审材料。把 DISPATCH.md 的总提示词和三份文件交给协调模型。CONTEXT.md 是背景摘要，公开仓库是现状依据。
2. 所有岗位使用同一版本 https://github.com/BrainLeech198/remote_code/tree/dea503d1637043cfb4a0372b4e1b05f41979a085 。如需本地阅读，在新目录中执行以下命令。

~~~sh
git clone https://github.com/BrainLeech198/remote_code.git remote-code-review
cd remote-code-review
git switch --detach dea503d1637043cfb4a0372b4e1b05f41979a085
git rev-parse HEAD
git status --short
~~~

3. 预期 HEAD 为 dea503d1637043cfb4a0372b4e1b05f41979a085，状态无输出。网页审查可直接定位上述链接并注明未运行。历史开发基线 15da788 上曾存在未提交变更，不能直接拿它代替本次提交。历史工作树 SHA-256 可能受换行转换影响。
4. 本次交接在 Windows 项目虚拟环境运行 python -B -m unittest discover -s tests -p "test*.py"，结果 OK，退出 0。历史 R02 执行和验收报告各记 82 项。本次保留测试文件原始内容，git diff --check 提示 tests/test_mcp.py 末尾多一个空行。没有本轮真实双机结果、正式发布或 GUI 体验签收。
5. 只私下交回协调报告和各岗原稿。审查无需写权限，成员邀请由所有者处理。请勿把个人信息、设备信息或真实凭据交给其他模型。
