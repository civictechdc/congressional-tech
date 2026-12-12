// Release preparation always computes the new bytes. A retained copy can save
// disk blocks on clone-capable filesystems, but can never supply new evidence.
import assert from 'node:assert/strict';
import {constants, copyFile, readFile, writeFile} from 'node:fs/promises';
import {join} from 'node:path';

export async function writeObject(directory, name, bytes, previous) {
  const target = join(directory, name);
  if (previous) {
    try {
      await copyFile(join(previous, name), target, constants.COPYFILE_FICLONE);
      assert(bytes.equals(await readFile(target)), 'Retained object differs from computed bytes: ' + name);
      return true;
    } catch (error) {
      if (error.code !== 'ENOENT') throw error;
    }
  }
  await writeFile(target, bytes);
  return false;
}
