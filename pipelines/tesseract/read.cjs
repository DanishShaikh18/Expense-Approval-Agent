const { createWorker, OEM, PSM } = require("tesseract.js");
const { readFileSync } = require("node:fs");

async function main() {
  const image = readFileSync(0);
  const worker = await createWorker("eng", OEM.LSTM_ONLY, {
    langPath: process.argv[2],
    gzip: false,
    cacheMethod: "none",
  });
  try {
    await worker.setParameters({
      tessedit_pageseg_mode: PSM.SINGLE_BLOCK,
      user_defined_dpi: "300",
    });
    const { data } = await worker.recognize(image);
    process.stdout.write(data.text);
  } finally {
    await worker.terminate();
  }
}

main().catch(() => process.exit(1));
