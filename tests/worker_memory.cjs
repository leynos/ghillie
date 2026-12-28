// Preload only for local qualification. Keep one JSON record per sample so
// parallel workers can share the trace without sharing a database.
const fs = require("node:fs");

if (process.env.WORKER_TRACE && process.argv[1]?.endsWith("pglite_manager.js")) {
  function sample(event) {
    const { rss, heapUsed, arrayBuffers } = process.memoryUsage();
    const record = { pid: process.pid, time: Date.now(), event, rss, heapUsed, arrayBuffers };
    fs.appendFileSync(process.env.WORKER_TRACE, JSON.stringify(record) + "\n");
  }
  sample("start");
  setInterval(() => sample("tick"), 500).unref();
  process.on("exit", () => sample("exit"));
}
