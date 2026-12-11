// AI_GENERATE_START-

import { createHash } from 'node:crypto';
import { cp, mkdir, mkdtemp, readFile, readdir, rename, rm, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const output = path.join(root, 'stock-desktop/src-tauri/target/core-package');
const temporaryRoot = path.join(root, '.tmp');
const schema = 'stock-desktop-core-package-v1';

async function sourceFiles(directory) {
  const result = [];
  for (const entry of await readdir(directory, { withFileTypes: true })) {
    if (entry.name === '__pycache__') continue;
    const file = path.join(directory, entry.name);
    if (entry.isDirectory()) result.push(...await sourceFiles(file));
    else if (entry.isFile() && (entry.name.endsWith('.py') || entry.name === 'trade_dates.txt')) result.push(file);
  }
  return result;
}

await mkdir(temporaryRoot, { recursive: true });
await mkdir(path.dirname(output), { recursive: true });
const temporary = await mkdtemp(path.join(temporaryRoot, 'desktop-core-package-'));
try {
  const files = [path.join(root, 'stock-core/pyproject.toml'), ...await sourceFiles(path.join(root, 'stock-core/src/stock_trading'))];
  const hashes = {};
  for (const file of files) {
    const relative = path.relative(root, file);
    const destination = path.join(temporary, relative);
    await mkdir(path.dirname(destination), { recursive: true });
    await cp(file, destination);
    hashes[relative.replaceAll('\\', '/')] = createHash('sha256').update(await readFile(file)).digest('hex');
  }
  await cp(path.join(root, 'LICENSE.txt'), path.join(temporary, 'LICENSE.txt'));
  await writeFile(path.join(temporary, 'manifest.json'), `${JSON.stringify({ schema, files: hashes }, null, 2)}\n`);
  try {
    const manifest = JSON.parse(await readFile(path.join(output, 'manifest.json'), 'utf8'));
    if (manifest.schema !== schema) throw new Error('现有核心包不属于本构建脚本，拒绝替换');
    await rm(output, { recursive: true });
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
  }
  await rename(temporary, output);
  console.log(`已准备轻量核心包：${files.length} 个源码与资源文件，不包含 Python 或第三方依赖`);
} finally {
  await rm(temporary, { recursive: true, force: true });
}

// AI_GENERATE_END-
