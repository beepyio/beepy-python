// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Joystery Ltd
// Plays one timeline on the mock API of the shared kit: node tests/mock.mjs <folder of the kit>
// Reads {"timeline", "apiKey", "userAgent"} as one line, writes the mock's address, and when the input closes writes the
// list of what was wrong.
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";

const kit = process.argv[2];
const { startMock } = await import(pathToFileURL(join(kit, "mock", "server.mjs")).href);
const lines = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
const call = JSON.parse((await lines.next()).value);

const names = call.timeline.map((entry) => entry.respond.fixture).filter((name) => name !== undefined);
const read = async (name) => [name, JSON.parse(await readFile(join(kit, "fixtures", `${name}.json`), "utf8"))];
const mock = await startMock({ fixtures: new Map(await Promise.all(names.map(read))) });
mock.play({ ...call, nowMs: Date.now() });
console.log(JSON.stringify(mock.url));
await lines.next();
console.log(JSON.stringify(mock.end()));
await mock.close();
