// Capture reviewer previews of an existing architecture comparison without a server.
import { mkdir, rm, rmdir, stat } from "node:fs/promises";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { chromium } from "playwright-core";

const VIEWPORTS = [{ name: "desktop", width: 1600, height: 1000 }];

export async function waitForImages(page) {
  await page.evaluate(async () => {
    await document.fonts.ready;
    await Promise.all(
      Array.from(document.images, async (image) => {
        await image.decode();
        if (!image.naturalWidth || !image.naturalHeight) {
          throw new Error(`Image did not load: ${image.currentSrc || image.src}`);
        }
      }),
    );
  });
}

export async function captureViewport(browser, source, output, viewport) {
  const context = await browser.newContext({
    viewport: { width: viewport.width, height: viewport.height },
    deviceScaleFactor: 1,
  });
  try {
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.on("requestfailed", (request) => errors.push(`Request failed: ${request.url()}`));
    page.on("console", (message) => {
      if (message.type() === "error") errors.push(message.text());
    });
    await page.goto(pathToFileURL(source).href, { waitUntil: "load", timeout: 15000 });
    await waitForImages(page);
    await page.screenshot({
      path: join(output, `${viewport.name}.png`),
      fullPage: true,
      animations: "disabled",
    });
    if (errors.length) throw new Error(errors.join("\n"));
  } finally {
    await context.close();
  }
}

async function cleanPartialOutput(output) {
  await Promise.all(VIEWPORTS.map(({ name }) => rm(join(output, `${name}.png`), { force: true })));
  await rmdir(output);
}

async function main() {
  const [sourceArgument, outputArgument, ...extra] = process.argv.slice(2);
  if (!sourceArgument || !outputArgument || extra.length) {
    throw new Error("Usage: node preview.mjs <comparison-index.html> <new-output-dir>");
  }
  const source = resolve(sourceArgument);
  const output = resolve(outputArgument);
  if (!(await stat(source)).isFile()) throw new Error(`Input is not a file: ${source}`);
  await mkdir(output);
  try {
    const browser = await chromium.launch();
    try {
      for (const viewport of VIEWPORTS) await captureViewport(browser, source, output, viewport);
    } finally {
      await browser.close();
    }
  } catch (error) {
    await cleanPartialOutput(output).catch(() => {});
    throw error;
  }
  process.stdout.write(`${JSON.stringify({ desktop: join(output, "desktop.png") })}\n`);
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch((error) => {
    process.stderr.write(`pr-architecture preview: ${error.message}\n`);
    process.exitCode = 1;
  });
}
