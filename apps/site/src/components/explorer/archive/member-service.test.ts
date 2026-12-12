import test from 'node:test';
import assert from 'node:assert/strict';
import {recordedCongresses, serviceHistory} from './member-service.ts';

test('recorded terms preserve changes of district and gaps in service',()=>{
  const term = {chamber:'House',party:'Democrat',state:'NJ',district:6};
  const periods=serviceHistory([{...term,congress:119},{...term,congress:118},{...term,congress:115},
    {...term,congress:117,district:3}]);
  assert.deepEqual(periods,[
    {description:'House · Democrat · NJ-6',period:'118th–119th Congresses, 115th Congress'},
    {description:'House · Democrat · NJ-3',period:'117th Congress'},
  ]);
  assert.equal(recordedCongresses(['119',null,undefined,119,'' ]),'119th Congress');
});
