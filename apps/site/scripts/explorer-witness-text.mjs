import {compareDirectoryRows,foldName,summarize} from '../src/components/explorer/reader/witness-directory.ts';
import {asciiTrigrams,safeQueryTrigrams,termHash,maximumPostingLength,witnessSearchBlockSize,witnessSearchBlockIndexSize} from '../src/components/explorer/reader/witness-text-index.ts';

function encode(ids) {
  let previous=0;const bytes=[];
  for(const id of ids){let d=id-previous;while(d>=128){bytes.push((d&127)|128);d=Math.floor(d/128);}bytes.push(d);previous=id;}
  return Buffer.from(bytes).toString('base64');
}
function compact({kind,key,label,names,foldedNames,shortNames,sharedDocuments,occurrences}) {
  return {kind,key,label,names,foldedNames,shortNames,sharedDocuments,
    occurrences:occurrences.map(({hearing,docs,positions,organizations,search})=>({hearing,docs,positions,organizations,search}))};
}
const sortKey=group=>{
  const label=group.label.trim().toLowerCase();return label.split(/\s+/).at(-1)+' '+label;
};
function recordTerms(group,freq) {
  const terms=new Set();
  for(const field of [group.names,...group.occurrences.flatMap(o=>o.organizations.concat(o.positions))]){
    for(const line of field.toLowerCase().split('\n')){
      const term=line.trim();
      if(term.length>=3&&term.length<=70)terms.add(term);
      for(const word of term.match(/[a-z]{3,}/g)??[]){
        terms.add(word);
        for(let i=3;i<=5&&i<word.length;i++)terms.add(word.slice(0,i));
      }
    }
  }
  for(const term of terms)freq.set(term,1+(freq.get(term)??0));
}
function contains(sorted,id) {
  let a=0,b=sorted.length;
  while(a<b){const m=Math.floor((a+b)/2);if(sorted[m]<id)a=m+1;else b=m;}
  return sorted[a]===id;
}
async function publishCommon(groups,postings,counts,freq,put) {
  const buckets=Array.from({length:128},()=>Object.create(null)),commonHashes=[];
  // Bound release work. Select literal terms from this release; each stored answer still uses
  // substring, folded-name, and per-appearance matching against every eligible group.
  const ranked=[...freq].sort((a,b)=>b[1]-a[1]||(a[0]<b[0]?-1:1));
  const phrases=ranked.filter(([term,count])=>term.includes(' ')&&count>=15).slice(0,900);
  const popular=new Set([...ranked.slice(0,3072),...phrases].map(([term])=>term));
  for(const term of popular){
    const grams=safeQueryTrigrams(term).sort((a,b)=>counts[a]-counts[b]).slice(0,4);
    if(!grams.length)continue;
    const ids=postings[grams[0]].filter(id=>grams.slice(1).every(g=>contains(postings[g],id)));
    if(new Set(ids.map(id=>Math.floor(id/witnessSearchBlockSize))).size<=48)continue;
    const filters={text:term,chamber:null,congress:null,committee:null},folded=foldName(term);
    const nameQuery={folded,bounded:' '+folded+' '};
    const rows=[];
    for(const id of ids){const row=summarize(groups[id].group,filters,nameQuery);if(row)rows.push({id,row});}
    rows.sort((a,b)=>compareDirectoryRows(a.row,b.row));
    const hash=termHash(term);
    const ranks=rows.length>60?await put(JSON.stringify(rows.map(match=>match.id))):undefined;
    buckets[hash%128][term]=await put(JSON.stringify({term,total:rows.length,rows:rows.slice(0,60).map(match=>match.row),ranks}));
    commonHashes.push(hash);
  }
  const common={};for(let i=0;i<buckets.length;i++)if(Object.keys(buckets[i]).length)common[i]=await put(JSON.stringify(buckets[i]));
  return {common,commonHashes};
}
export async function publishWitnessText(mode,iterator,put) {
  const groups=Array.from(iterator,g=>({group:g,sort:sortKey(g)})).sort((a,b)=>a.sort<b.sort?-1:a.sort>b.sort?1:0);
  const counts=Array(17576).fill(0),postings=Array.from({length:17576},()=>[]);
  const blocks=[],freq=new Map();
  for(let start=0;start<groups.length;start+=witnessSearchBlockSize) {
    const values=groups.slice(start,start+witnessSearchBlockSize).map(({group},i)=>{
      const g=compact(group);
      recordTerms(g,freq);
      const pieces=[g.names,g.foldedNames,...(g.shortNames??[]),...g.occurrences.map(o=>o.search)];
      for(const gram of asciiTrigrams(pieces.join('\n'))){
        counts[gram]++;postings[gram].push(start+i);
      }
      return g;
    });
    blocks.push(await put(JSON.stringify(values)));
  }
  const leaves=[];
  for(let i=0;i<blocks.length;i+=witnessSearchBlockIndexSize)
    leaves.push(await put(JSON.stringify(blocks.slice(i,i+witnessSearchBlockIndexSize))));
  const byPrefix={};
  for(let i=0;i<postings.length;i+=26){
    const bucket=Object.fromEntries(postings.slice(i,i+26).flatMap((ids,n)=>ids.length&&ids.length<=maximumPostingLength?[[n,encode(ids)]]:[]));
    if(Object.keys(bucket).length)byPrefix[Math.floor(i/26)]=await put(JSON.stringify(bucket));
  }
  const common=await publishCommon(groups,postings,counts,freq,put);
  return await put(JSON.stringify({schema:1,mode,total:groups.length,counts,postings:byPrefix,groups:leaves,...common}));
}
