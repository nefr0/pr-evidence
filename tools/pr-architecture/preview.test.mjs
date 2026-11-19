import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { access, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const runFile = promisify(execFile);
const preview = fileURLToPath(new URL("./preview.mjs", import.meta.url));

async function withFixture(content, check) {
  const directory = await mkdtemp(join(tmpdir(), "pr-preview-test-"));
  try {
    const source = join(directory, "index.html");
    const output = join(directory, "previews");
    await writeFile(source, content);
    await check(source, output);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
}

test("captures full-page desktop preview without overwriting", async () => {
  await withFixture(
    '<html><body style="margin:0;height:1400px">Comparison</body></html>',
    async (source, output) => {
      await runFile(process.execPath, [preview, source, output]);
      const contents = await readFile(join(output, "desktop.png"));
      assert.equal(contents.readUInt32BE(16), 1600);
      assert.equal(contents.readUInt32BE(20), 1400);
      const original = await readFile(join(output, "desktop.png"));
      await assert.rejects(runFile(process.execPath, [preview, source, output]), /EEXIST/);
      assert.deepEqual(await readFile(join(output, "desktop.png")), original);
    },
  );
});

for (const [name, content] of [
  ["broken images", '<html><body><img src="missing.png"></body></html>'],
  [
    "page errors",
    '<html><body><script>throw new Error("broken comparison");</script></body></html>',
  ],
]) {
  test(`rejects ${name} and removes partial output`, async () => {
    await withFixture(content, async (source, output) => {
      await assert.rejects(runFile(process.execPath, [preview, source, output]));
      await assert.rejects(access(output), { code: "ENOENT" });
    });
  });
}
