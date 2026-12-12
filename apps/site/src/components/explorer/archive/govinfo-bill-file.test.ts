import test from 'node:test';
import assert from 'node:assert/strict';
import {govInfoBillFile} from './govinfo-bill-file.ts';

test('package text versions share a key across filename case and format',()=>{
  const expected={packageId:'bills-119hr1431ih',billKey:'119-hr-1431',versionLabel:'Introduced in the House'};
  assert.deepEqual(govInfoBillFile('BILLS-119HR1431ih.pdf'),expected);
  assert.deepEqual(govInfoBillFile('BILLS-119hr1431ih.xml'),expected);
  const passed=govInfoBillFile('BILLS-119hr1431eh.pdf');
  assert.equal(passed?.versionLabel,'Passed by the House');
  assert.notEqual(passed?.packageId,expected.packageId);
});

test('unrecognized filenames stay separate, while an unfamiliar published version retains its designation',()=>{
  assert.equal(govInfoBillFile('Report on BILLS-119hr1431ih.pdf'),null);
  assert.equal(govInfoBillFile('BILLS-119hr1431ih-copy.pdf'),null);
  assert.equal(govInfoBillFile('BILLS-119s12pcs.pdf')?.versionLabel,'Bill text (PCS)');
});
