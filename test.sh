#!/bin/sh
# 跑全部测试。一律读示例配置，跟 instance/、config.json 里填的是什么无关。后端测试要连一个 PG 测试库，见 be/test/pgtest.py。
set -u
cd "$(dirname "$0")"
fail=0
for t in fe/test/*.test.mjs; do (cd fe && node --conditions=example-instance --experimental-strip-types "test/$(basename "$t")" >/dev/null) || { echo "FAIL $t"; fail=1; }; done
for t in be/test/test_*.py; do python3 "$t" >/dev/null 2>&1 || { echo "FAIL $t"; fail=1; }; done
[ $fail = 0 ] && echo 全部通过
exit $fail
