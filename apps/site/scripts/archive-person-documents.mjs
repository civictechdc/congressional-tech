import assert from 'node:assert/strict';
import {stringify} from 'devalue';

// Store the metadata search membership. The person card also includes hearing-package
// documents and cannot supply this membership or the search-specific date/source fields.
export async function publishPersonDocuments({ctx,entities,keys,displayedRow,object,blocks,maximumBytes}){
  const groups={},buckets=new Map(),stats={keys:0,rows:0,hidden:0,oversize:[]};
  // Older releases may store dates as labels. Their reader uses list order instead.
  if(!(ctx.columns.get('document_date')?.packed instanceof Float64Array)){
    return {index:{maxCaptured:0,groups},stats};
  }
  let maxCaptured=0;
  for(const v of ctx.columns.get('first_captured')?.packed??[])if(v>maxCaptured)maxCaptured=v;
  for(const key of new Set(keys)){
    const bucket=key.slice(-2);
    if(!buckets.has(bucket))buckets.set(bucket,[]);
    buckets.get(bucket).push(key);
  }
  for(const [suffix,bucket] of [...buckets].sort()){
    const writer=blocks();
    for(const key of bucket.sort()){
      const {allowedRows}=await entities.prepareQuery({person:key});
      assert(allowedRows instanceof Set,'Person search needs an explicit set of rows.');
      const rows=[];
      for(const i of [...allowedRows].sort((a,b)=>a-b)){
        if(ctx.value('hidden',i)){stats.hidden++;continue;}
        rows.push(displayedRow(i));
      }
      const encoded=stringify(rows);
      if(Buffer.byteLength(JSON.stringify(encoded))>maximumBytes-1024){stats.oversize.push(key);continue;}
      await writer.add(key,encoded);
      stats.keys++;stats.rows+=rows.length;
    }
    const ranges=await writer.finish();
    if(ranges.length)groups[suffix]=await object(ranges);
  }
  return {index:{maxCaptured,groups},stats};
}
