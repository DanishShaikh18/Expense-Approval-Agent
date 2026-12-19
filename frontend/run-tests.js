import { spawnSync } from "node:child_process";
const python =
  process.env.TEST_PYTHON ||
  (process.platform === "win32"
    ? ".tools/py313/Scripts/python.exe"
    : ".tools/py313/bin/python");
const result = spawnSync(python, ["-m", "evaluations.browser_server"], {
  cwd: "..",
  stdio: "inherit",
});
if (result.error) throw result.error;
process.exitCode = result.status ?? 1;
