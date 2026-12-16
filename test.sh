#!/bin/sh
# 跑全部测试。实例配置缺就先用示例的。后端测试要连一个 PG 测试库，见 be/test/pgtest.py。
set -u
cd "$(dirname "$0")"
node fe/scripts/ensure-instance.mjs
[ -f be/app/config.json ] || cp be/app/config.example.json be/app/config.json
fail=0
for t in fe/test/*.test.mjs; do (cd fe && node --experimental-strip-types "test/$(basename "$t")" >/dev/null) || { echo "FAIL $t"; fail=1; }; done
for t in be/test/test_*.py; do python3 "$t" >/dev/null 2>&1 || { echo "FAIL $t"; fail=1; }; done
[ $fail = 0 ] && echo 全部通过
exit $fail
