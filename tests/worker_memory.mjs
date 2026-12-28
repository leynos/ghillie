/**
 * @file Sample bridge memory and lifetime during local qualification.
 * Set WORKER_TRACE to a shared JSON Lines file and preload this module
 * with node --import before starting the PGlite manager.
 */
import fs from "node:fs";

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
