import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {build} from 'esbuild';
import React from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
const require=createRequire(import.meta.url);
async function compile(name){
  const result=await build({entryPoints:[new URL('../src/components/explorer/archive/'+name,import.meta.url).pathname],bundle:true,platform:'node',format:'cjs',packages:'external',write:false,define:{'import.meta.env':'globalThis.__IMPORT_META_ENV__'}});
  const compiled={exports:{}};new Function('require','module','exports',result.outputFiles[0].text)(require,compiled,compiled.exports);return compiled.exports;
}
const {
  ArchiveDetail,
  ArchiveRows,
  HearingDetail,
  CommitteeDetail,
  WitnessDetail,
  OrganizationDetail,
  PersonDetail,
  MemberDetail,
  SubjectDetail,
}=await compile('ArchiveDetail.tsx');
let formatting;const formatModule=()=>formatting??=compile('ArchiveFormats.tsx');
const row={list_row:0,filename:'Report.pdf',title:'Publisher report',format:'pdf',date_kind:'captured',first_captured:'2024-01-02',document_date:'2023-12-01',meeting_keys:['118001','118002'],hidden:false};
const detail={link_key:new Uint8Array(8).fill(17),saved_body:new Uint8Array(32).fill(17),saved_suffix:'.gz',saved_bytes:101*1024*1024,saved_media_type:'application/pdf',document_date_source:'publisher',removed_on:'2024-03-01',alternates:[{format:'xml',body:new Uint8Array(32).fill(18),suffix:'.gz',size:50}]};
const render=entry=>renderToStaticMarkup(React.createElement(ArchiveDetail,{entry,meetings:[{event_id:118001,title:'Transportation hearing'}],versions:[{...row,list_row:3}],rawBase:'https://raw.test/',onSelect:()=>{},onHearing:()=>{},onOpenSaved:()=>{}}));

test('release detail shows public dates, physical copies, alternates and sources',()=>{
  const html=render({document:row,detail,sources:[{url:'https://publisher.test/report',listed_on:'https://publisher.test/hearing',link_text:'Witness report',member_path:'member/report.pdf'}],recoveries:[]});
  for(const text of ['Publisher report','Captured 2024-01-02','2023-12-01 (publisher)','Removed from the hearing page by the committee on 2024-03-01','compressed download','XML','Transportation hearing','118002','Other versions','https://publisher.test/hearing','member/report.pdf'])assert(html.includes(text),text);
  for(const text of ['body_key','http_status','response_usable'])assert(!html.includes(text),text);
});

test('publisher evidence shows recorded failures and omitted resolutions',()=>{
  const html=render({document:{...row,format:'html'},detail:{...detail,saved_media_type:'text/html',
    main_content:{outcome:'unreadable',reason:'timeout',decision_id:'fixture-timeout'}},sources:[],recoveries:[]});
  for(const text of ['The HTML reader could not process this saved page.','timeout','fixture-timeout','Open original saved page'])assert(html.includes(text),text);
  const limited=render({document:{...row,format:'html'},detail:{...detail,saved_media_type:'text/html',
    main_content:{outcome:'fallback',evidence_limited:true,facts_limited:true}},sources:[],recoveries:[]});
  assert(limited.includes('The HTML reading exceeded the publisher metadata size limit.'));
  assert(limited.includes('Some publisher evidence exceeded the detail size limit.'));
  assert(limited.includes('Open original saved page'));
});

test('all recovery kinds and hidden direct links show their recorded decisions',()=>{
  const recoveries=['recovered_document','official_substitute','requested_content_in_official_hearing'].map(kind=>({kind,body:new Uint8Array(32).fill(19),suffix:'.gz',bytes:20,recovered_url:'https://recovery.test/file',imported_at:'2020-01-01',identity_note:'Recorded identity evidence'}));
  const html=render({document:{...row,hidden:true},detail:{...detail,saved_body:null,review_note:'Superseded complete record',review_decided_at:'2024-02-02'},recoveries,sources:[{url:'javascript:alert(1)',listed_on:'https://u:p@publisher.test/secret'}]});
  for(const text of ['Removed by review','Superseded complete record','2024-02-02','Recovered document','Official substitute','Requested content in an official hearing','Recorded identity evidence'])assert(html.includes(text),text);
  assert(!html.includes('href="javascript:'));assert(!html.includes('href="https://u:p@'));
});

test('list rows distinguish editions and import dates without inventing captures',()=>{
  const html=renderToStaticMarkup(React.createElement(ArchiveRows,{rows:[
    row,
    {...row,list_row:1,document_date:null},
    {...row,list_row:2,document_date:null,date_kind:'import_day',first_captured:null,in_archive_since:'2020-01-02'}
  ],onSelect:()=>{}}));
  assert(html.includes('Captured 2024-01-02'));assert(html.includes('In our archive since 2020-01-02 (original capture date not recorded)'));assert(html.includes('2023-12-01'));
  const datedOnly=renderToStaticMarkup(React.createElement(ArchiveRows,{rows:[row],onSelect:()=>{}}));
  assert(datedOnly.includes('Document date: 2023-12-01'));
  assert(!datedOnly.includes('Captured 2024-01-02'),'List row omits redundant capture date when document date is present');
});

test('recovery detail preserves authored continuations and withholds only legacy boilerplate',()=>{
  const legacy='Reconciled from pinned accepted mappings '+'7'.repeat(64);
  const sentinel=legacy+'; receipt categories preserved';
  const recovery={kind:'recovered_document',body:new Uint8Array(32).fill(19),suffix:'.gz',bytes:20};
  for(const note of [null,legacy,sentinel]){
    const html=render({document:row,detail,sources:[],recoveries:[{...recovery,identity_note:note}]});
    assert(html.includes('Recovered document'));
    assert(!html.includes('Reconciled from pinned accepted mappings'));
    assert(!html.includes('<p>null</p>'));
  }
  for(const note of ['The hearing contains the requested statement.',
    sentinel+'; reviewed against the committee index',
    legacy+'; the committee index identifies the statement.']){
    const html=render({document:row,detail,sources:[],recoveries:[{...recovery,identity_note:note}]});
    assert(html.includes(`<p>${note}</p>`),note);
    assert(html.includes('Recovered document'));
  }
});

test('blank and generic scrape titles fall back to clean congressional context and true file formats',()=>{
  const zipEntry={
    document:{...row,list_row:9,filename:'CHRG-109hhrg32242.zip',title:'ZIP',format:'json',congress:109,committee_keys:['hsju00'],document_kind:['published-hearing'],measure_keys:['109-hr-475']},
    detail:{...detail,saved_bytes:590,saved_media_type:'application/json'},
    sources:[{url:'https://publisher.test/CHRG-109hhrg32242.zip',member_path:'CHRG-109hhrg32242.zip'}],
    recoveries:[{kind:'recovered_document',body:new Uint8Array(32).fill(19),suffix:'.gz',bytes:590,imported_at:'2024-01-01',identity_note:'Reconciled from pinned accepted mappings 00922c1eb29d84cdf68b1d17fb00e050f443942f13b3d35e775192ff42b73864; receipt categories preserved'}]
  };
  const detailHtml=render(zipEntry);
  assert(detailHtml.includes('<h2>CHRG-109hhrg32242.zip</h2>'));
  assert(!detailHtml.includes('<h2>ZIP</h2>'));
  assert(detailHtml.includes('Open saved ZIP'));
  assert(detailHtml.includes('(590 B)'));
  assert(detailHtml.includes('109th Congress'));
  assert(detailHtml.includes('House Judiciary'));
  assert(detailHtml.includes('Published Hearing'));
  assert(detailHtml.includes('H.R. 475'));
  assert(!detailHtml.includes('Reconciled from pinned accepted mappings'));
  assert(!detailHtml.includes('File in archive: CHRG-109hhrg32242.zip'));

  const blankRowsHtml=renderToStaticMarkup(React.createElement(ArchiveRows,{rows:[
    {...row,list_row:10,filename:'',title:null,format:'pdf',saved_kind:'recovery',congress:118,committee_keys:['hsju01'],document_kind:['witness-statement']}
  ],onSelect:()=>{}}));
  assert(blankRowsHtml.includes('Witness Statement — House Judiciary'));
  assert(blankRowsHtml.includes('118th Congress') && blankRowsHtml.includes('>House Judiciary</a>') && blankRowsHtml.includes('Witness Statement'));
  assert(blankRowsHtml.includes('?tab=committees&amp;committee=hsju01'));
});


test('new counterpart and related-file claims retain their exact meaning on the page',async()=>{
  const fixture=JSON.parse(await readFile(new URL('./fixtures/recovery-labels.json',import.meta.url),'utf8'));
  for(const kind of fixture.render_cases){
    const html=render({document:row,detail:{...detail,saved_body:null},sources:[],recoveries:[{kind,body:new Uint8Array(32).fill(19),suffix:'.gz',bytes:20,imported_at:'2024-01-01'}]});
    assert(html.includes(fixture.expected_labels[kind]),kind);
    assert(html.includes('Recovered and related files'));
    assert(!html.includes('Recovered document'),kind+' is not a recovered original');
    assert(!html.includes('Official substitute'),kind+' retains its narrower claim');
  }
});

test('a recovery with no import record omits the date line and retains its source',()=>{
  const html=render({document:row,detail:{...detail,saved_body:null},sources:[],recoveries:[{kind:'recovered_document',body:new Uint8Array(32).fill(19),suffix:'.gz',bytes:20,imported_at:null,recovered_url:'https://recovery.test/seed-copy'}]});
  assert(html.includes('Recovered document'));
  assert(html.includes('https://recovery.test/seed-copy'));
  assert(!html.includes('Added to the archive'));
  assert(!html.includes('unknown'));
});


test('all measured seed formats keep their exact option values and counts with readable labels',async()=>{
  const {JSDOM}=await import('jsdom');
  const fixture=JSON.parse(await readFile(new URL('./fixtures/archive-formats.json',import.meta.url),'utf8'));
  const {ArchiveFormatFilter,formatLabel}=await formatModule();
  const html=renderToStaticMarkup(React.createElement(ArchiveFormatFilter,{options:fixture.formats,value:'application/x-mpegurl',onChange:()=>{}}));
  const dom=new JSDOM(html);try{
    const select=dom.window.document.querySelector('select');
    assert.equal(select.value,'application/x-mpegurl');
    assert.equal(select.options.length,fixture.formats.length+1);
    assert.equal(fixture.formats.reduce((sum,item)=>sum+item.count,0),fixture.rows);
    for(const item of fixture.formats){
      const option=[...select.options].find(option=>option.value===item.value);
      assert(option,item.value);assert.equal(option.textContent,`${item.label} (${item.count.toLocaleString('en-US')})`);
      assert.equal(option.parentElement.label,item.section);assert.equal(formatLabel(item.value),item.label);
    }
    for(const item of fixture.additional_formats)assert.equal(formatLabel(item.value),item.label);
    assert.equal(formatLabel('APPLICATION/X-MPEGURL'),'HLS playlist (MPEGURL)');
    assert.equal(formatLabel('new-format'),'Other format (new-format)');
    assert.equal(formatLabel(null),'Format not recorded');
  }finally{dom.window.close();}
});

test('response states remain explicit and selectable rather than masquerading as file formats',async()=>{
  const {ArchiveFormatFilter}=await formatModule();
  const html=renderToStaticMarkup(React.createElement(ArchiveFormatFilter,{options:[{value:'challenge_html',count:9},{value:'html_requires_document_discovery',count:5402}],value:'challenge_html',onChange:()=>{}}));
  assert(html.includes('Recorded response states'));assert(html.includes('Access-check page (not document content) (9)'));
  assert(html.includes('value="challenge_html" selected=""'));assert(!html.includes('CHALLENGE_HTML'));
  assert(html.includes('Page awaiting document discovery (5,402)'));
});

test('rows and saved-copy links share format labels without changing recorded file types',()=>{
  const changed={...row,format:'application/x-mpegurl'};
  const rows=renderToStaticMarkup(React.createElement(ArchiveRows,{rows:[changed],onSelect:()=>{}}));
  const html=render({document:changed,detail:{...detail,alternates:[{format:'docx',body:new Uint8Array(32).fill(18),suffix:'.gz',size:50}]},sources:[],recoveries:[]});
  assert(rows.includes('HLS playlist (MPEGURL)'));assert(!rows.includes('APPLICATION/X-MPEGURL'));
  assert(html.includes('Open saved HLS playlist (MPEGURL)'));assert(html.includes('Open alternate Word document (DOCX)'));
  assert.equal(changed.format,'application/x-mpegurl');
});

test('detail view derives committees from facts and URLs, renders GovInfo package links, and honors BASE_URL',()=>{
  globalThis.__IMPORT_META_ENV__={BASE_URL:'/congressional-tech/'};
  try{
    const derivedEntry={
      document:{...row,congress:118,committee_keys:[],meeting_keys:['118001']},
      detail:{
        ...detail,
        package_id:'CHRG-118hhrg55469',
        facts:[{field:'committee_code',value:'ap06'}],
      },
      sources:[
        {url:'https://docs.house.gov/meetings/SY/SY15/20240101/118001/HHRG-118-SY15-Wstate.pdf',listed_on:'https://www.csce.gov/hearings'},
      ],
      recoveries:[{kind:'recovered_document',body:new Uint8Array(32).fill(19),suffix:'.gz',bytes:50,recovered_url:'https://d1dth6e84htgma.cloudfront.net/doc.pdf'}],
    };
    const html=renderToStaticMarkup(React.createElement(ArchiveDetail,{
      entry:derivedEntry,
      meetings:[{event_id:118001,title:'Transportation infrastructure hearing'}],
      versions:[],
      rawBase:'https://raw.test/',
      onSelect:()=>{},
      onHearing:()=>{},
      onCommittee:()=>{},
      onOpenSaved:()=>{},
    }));
    assert(html.includes('House Appropriations — Interior, Environment, &amp; Related Agencies'));
    assert(html.includes('House Science, Space, &amp; Technology — Research &amp; Technology'));
    assert(html.includes('Helsinki Commission'));
    assert(html.includes('House Energy &amp; Commerce'));
    assert(!html.includes('/dashboard/'));
    assert(html.includes('href="https://www.govinfo.gov/app/details/CHRG-118hhrg55469"'));
    assert(html.includes('>Transportation infrastructure hearing</a>'));

    const selectSubHtml=render({
      document:{...row,congress:118,committee_keys:['hlfd00','hlvc00','hsap10','hsfa16','hsvr10']},
      detail,
      sources:[],
      recoveries:[],
    });
    assert(selectSubHtml.includes('House Judiciary — Select Subcommittee on the Weaponization of the Federal Government'));
    assert(selectSubHtml.includes('House Oversight &amp; Accountability — Select Subcommittee on the Coronavirus Pandemic'));
    assert(selectSubHtml.includes('House Appropriations — Energy &amp; Water Development'));
    assert(selectSubHtml.includes('House Foreign Affairs — Africa'));
    assert(selectSubHtml.includes('House Veterans&#x27; Affairs — Economic Opportunity'));
  }finally{
    delete globalThis.__IMPORT_META_ENV__;
  }
});

test('hearing evidence distinguishes the roster, record entries and publisher links',()=>{
  const html=renderToStaticMarkup(React.createElement(HearingDetail,{meeting:{
    event_id:100031,title:'A hearing',witnesses:[
      {witness_key:'witness',name:'Witness Example',testified:true},
      {witness_key:'statement',name:'Statement Example',witness_type:'statement_for_record',testified:false},
      {witness_key:'bio',name:'Biography Author',witness_type:'record_material'},
    ],
    document_references:[{collection:'meetingDocuments',ordinal:0,name:'Printed Hearing Record',
      role:'Support Document',format:'PDF',url:'https://www.congress.gov/example.pdf'}],
  }}));
  assert(html.includes('Witnesses and record entries (1 on the roster)'));
  assert(html.includes('Statement for the record'));
  assert(html.includes('Biography Author'));
  assert(html.includes('Record material'));
  const biography=renderToStaticMarkup(React.createElement(WitnessDetail,{witness:{
    witness_key:'bio',name:'Biography Author',witness_type:'record_material',
    appearances:[{event_id:100031,title:'A hearing'}],
  }}));
  assert(biography.includes('Record material'));
  assert(biography.includes('Hearings (1)'));
  assert(!biography.includes('Congressional Witness'));
  for(const value of ['Printed Hearing Record','Support Document','Publisher format PDF','https://www.congress.gov/example.pdf']){
    assert(html.includes(value));
  }
});

test('hearing lists publisher documents with or without URLs',async()=>{
  const {JSDOM}=await import('jsdom');
  const html=renderToStaticMarkup(React.createElement(HearingDetail,{meeting:{
    event_id:100031,title:'A hearing',document_references:[
      {collection:'meetingDocuments',ordinal:0,name:'Markup agenda',description:'Committee agenda',role:'Agenda',url:null},
      {collection:'witnessDocuments',ordinal:0,description:'Written statement',format:'PDF',url:null},
      {collection:'meetingDocuments',ordinal:1,name:'Published report',url:'https://www.congress.gov/example.pdf'},
    ],
  }}));
  const dom=new JSDOM(html);
  try{
    const heading=[...dom.window.document.querySelectorAll('h3')]
      .find(node=>node.textContent==='Documents listed by Congress.gov');
    assert.ok(heading);
    const [agenda,statement,report]=heading.nextElementSibling.children;
    assert.equal(agenda.querySelector('strong')?.textContent,'Markup agenda');
    assert.equal(agenda.querySelector('p')?.textContent,'Committee agenda');
    assert.equal(agenda.querySelector('a'),null);
    assert.equal(statement.querySelector('strong')?.textContent,'Written statement');
    assert.match(statement.textContent,/Witness document · Publisher format PDF/);
    assert.equal(statement.querySelector('a'),null);
    assert.equal(report.querySelector('a')?.textContent,'Published report');
    assert.equal(report.querySelector('a')?.href,'https://www.congress.gov/example.pdf');
  }finally{
    dom.window.close();
  }
});

test('hearing captions keep separate saved bodies and label HLS as a download',()=>{
  const first='a'.repeat(64), second='b'.repeat(64);
  const html=renderToStaticMarkup(React.createElement(HearingDetail,{
    rawBase:'https://raw.test/',
    meeting:{event_id:100,videos:[{video_key:'recording-a',url:'https://fixture.test/video',tracks:[
      {sha256:first,suffix:'.gz',language:'en',format:'vtt',production:'live'},
      {sha256:second,suffix:'',language:'en',format:'m3u8',production:'archive'},
    ]}]},
  }));
  assert(html.includes('data-recording-key="recording-a"'));
  for(const text of ['https://fixture.test/video',`https://raw.test/bodies/sha256/aa/${first}.gz`,
    `https://raw.test/bodies/sha256/bb/${second}`,'en · vtt · live','en · m3u8 · archive',
    'Download saved HLS playlist','Playback is unavailable here.','download=""'])assert(html.includes(text),text);
});

test('hearing transcript inventory preserves printed, committee and caption source labels',()=>{
  const body='c'.repeat(64);
  const html=renderToStaticMarkup(React.createElement(HearingDetail,{
    rawBase:'https://raw.test/',onSelect:()=>{},
    meeting:{event_id:100,videos:[{video_key:'senate:source-control',tracks:[
      {sha256:body,suffix:'.gz',language:'en',format:'m3u8',production:'live'},
    ]}],transcripts:[
      {source:'printed_hearing',package_id:'CHRG-118hhrg12345',list_row:0,formats:['pdf']},
      {source:'committee_transcript',title:'Committee verbatim record',list_row:1,formats:['pdf']},
      {source:'captions',video_key:'senate:source-control',formats:['m3u8'],language:'en',production:'live'},
    ]},
  }));
  for(const text of ['Transcripts and captions','Read published record','Committee transcript',
    'CHRG-118hhrg12345','Committee verbatim record','senate:source-control',
    'Captions or subtitles · en · m3u8 · live',`https://raw.test/bodies/sha256/cc/${body}.gz`,
    'Download saved HLS playlist'])assert(html.includes(text),text);
  assert(!html.includes('<h3>Official Transcripts</h3>'));
  assert.equal((html.match(/class="explorer-text-button"/g)||[]).length,2,
    'Both genuine document sources keep their existing document actions.');
});

test('same-named committees link to their respective chambers in bill profiles and previews', async()=>{
  const {JSDOM}=await import('jsdom');
  const name='Committee on the Judiciary';
  const committeesCatalog=[
    {system_code:'hsju00',name,chamber:'house'},
    {system_code:'ssju00',name,chamber:'senate'},
    {system_code:'hsag00',name:'Committee on Agriculture',chamber:'house'},
  ];
  const subject={bill_id:'118-hconres-40',committees:committeesCatalog.map(c=>c.system_code)};
  for(const compact of [false,true]){
    const html=renderToStaticMarkup(React.createElement(SubjectDetail,{subject,committeesCatalog,compact}));
    const doc=JSDOM.fragment(html);
    const label=code=>doc.querySelector('a[href*="committee='+code+'"]').textContent;
    assert.equal(label('hsju00'),'House · '+name);
    assert.equal(label('ssju00'),'Senate · '+name);
    assert.equal(label('hsag00'),'Committee on Agriculture');
  }
});

test('subject committee cards count every published occurrence when action labels and dates coincide', async()=>{
  const {JSDOM}=await import('jsdom');
  const action={system_code:'hspw00',activity:'Discharged from',date:'2023-05-23T00:00:00.000Z'};
  const subject={bill_id:'118-hr-3316',committee_activities:[
    action,action,action,{...action,system_code:'hspw05'}, {...action,date:'2023-05-24'},
  ]};
  for(const compact of [false,true]){
    const html=renderToStaticMarkup(React.createElement(SubjectDetail,{subject,compact}));
    const dom=new JSDOM(html);
    try{
      const main=dom.window.document.querySelector('a[href*="committee=hspw00"]').closest('li');
      const sub=dom.window.document.querySelector('a[href*="committee=hspw05"]').closest('li');
      assert.deepEqual([...main.querySelectorAll('li')].map(row=>row.textContent),[
        'Discharged from · 2023-05-23 · 3 recorded actions','Discharged from · 2023-05-24',
      ]);
      assert.equal(sub.querySelector('li').textContent,'Discharged from · 2023-05-23');
    }finally{dom.window.close();}
  }
});

test('nomination committee actions retain publisher precision and stay separate from floor votes',()=>{
  const html=renderToStaticMarkup(React.createElement(SubjectDetail,{subject:{
    nomination_id:'119-pn-1011',kind:'nomination',description:'Charles Baldis',
    committee_activities:[{system_code:'ssga00',activities:[{name:'Reported By',date:'2026-07-22T14:47:05Z'}]}],
    floor_votes:[{vote_id:'119-s-1-225',date:'2026-08-07',result:'Confirmed'}],
  }}));
  assert(html.includes('2026-07-22T14:47:05Z'));
  assert(html.includes('Individual nominee details are unavailable in this release.'));
  assert(!html.includes('Nominees (0)'));
  assert(html.indexOf('Committee activities') < html.indexOf('Floor Votes'));

  const emptyNomineesHtml=renderToStaticMarkup(React.createElement(SubjectDetail,{subject:{
    nomination_id:'119-pn-1012',kind:'nomination',description:'Alex Smith',nominees:[],
  }}));
  assert(emptyNomineesHtml.includes('Individual nominee details are unavailable in this release.'));
  assert(!emptyNomineesHtml.includes('Nominees (0)'));

  const populatedNomineesHtml=renderToStaticMarkup(React.createElement(SubjectDetail,{subject:{
    nomination_id:'118-pn-730-2',kind:'nomination',nominees:[{name:'Jane Doe',position_title:'Administrator'}],
  }}));
  assert(populatedNomineesHtml.includes('Nominees (1)'));
  assert(populatedNomineesHtml.includes('Jane Doe'));
  assert(!populatedNomineesHtml.includes('Individual nominee details are unavailable in this release.'));
});

test('Phase-2 entity detail components render hearings, committees, witnesses, members, bills, and nominations with cross-links',()=>{
  const hearingHtml=renderToStaticMarkup(React.createElement(HearingDetail,{
    meeting:{
      event_id:118001,
      chamber:'house',
      congress:118,
      title:'Transportation infrastructure hearing',
      meeting_date:'2024-05-01',
      meeting_type:'hearing',
      status:'held',
      sittings:[{datetime:'2024-05-01T10:00:00Z',building:'Rayburn',room:'2167'}],
      committees:[{committee_key:'hspw00',system_code:'hspw00',name:'House Committee on Transportation and Infrastructure'}],
      subjects:[{subject_key:'118-hr-1234',short_title:'Surface Transportation Modernization Act'},{subject_key:'118-pn-730-2',citation:'PN730-2',title:'Jane Doe nomination'}],
      videos:[{video_key:'youtube:yt118001',source:'youtube',url:'https://www.youtube.com/watch?v=yt118001',title:'Hearing Livestream',duration_seconds:5420,tracks:[{label:'English captions',url:'https://fixture.test/captions.vtt'}]}],
      transcripts:[{jacket_number:'55-123',title:'Official Hearing Transcript',list_row:0}],
      witnesses:[{witness_key:'smith_jane',name:'Dr. Jane Smith',organization:'National Transit Institute',position:'Director',panel:1,documents:[row]}],
    },
    onSelect:()=>{},
    onCommittee:()=>{},
    onSubject:()=>{},
    onWitness:()=>{},
    onMember:()=>{},
  }));
  for(const text of [
    'Transportation infrastructure hearing',
    'Rayburn 2167',
    'House Committee on Transportation and Infrastructure',
    'H.R. 1234 — Surface Transportation Modernization Act',
    'PN730-2 — Jane Doe nomination',
    'Hearing Livestream',
    '1:30:20',
    'English captions',
    'Official Hearing Transcript',
    'Dr. Jane Smith',
    'National Transit Institute',
  ])assert(hearingHtml.includes(text),`Missing in HearingDetail: ${text}`);
  assert(!hearingHtml.includes('/dashboard/'));

  const committeeHtml=renderToStaticMarkup(React.createElement(CommitteeDetail,{
    committee:{
      committee_key:'hspw00',
      system_code:'hspw00',
      chamber:'house',
      type:'standing',
      current_name:'House Committee on Transportation and Infrastructure',
      resolved_name:'House Committee on Transportation and Infrastructure',
      jurisdiction:'Transportation, highways, aviation, and water resources.',
      url:'https://transportation.house.gov',
      doc_count:42,
      hearing_count:5,
      active_congress:118,
      roster_congresses:[118,117],
      names:[
        {name:'House Committee on Public Works and Transportation',start:'1975-01-03',end:'1995-01-03'},
        {name:'House Committee on Transportation and Infrastructure',start:'1995-01-03',end:null},
      ],
      subcommittees:[{committee_key:'hspw12',current_name:'Highways and Transit'}],
      roster:[{bioguide_id:'G000546',name:'Sam Graves',party:'R',state:'MO',role:'Chair'},{bioguide_id:'S000510',name:'Adam Smith',party:'D',state:'WA',role:'Ranking Member'}],
      hearings:[{event_id:118001,title:'Transportation infrastructure hearing',meeting_date:'2024-05-01'}],
    },
    onCommittee:()=>{},
    onHearing:()=>{},
    onMember:()=>{},
  }));
  for(const text of [
    'House Committee on Transportation and Infrastructure',
    'Transportation, highways, aviation, and water resources.',
    'House Committee on Public Works and Transportation',
    'Highways and Transit',
    'Sam Graves',
    'Adam Smith',
  ])assert(committeeHtml.includes(text),`Missing in CommitteeDetail: ${text}`);
  assert(!committeeHtml.includes('/dashboard/'));

  const witnessHtml=renderToStaticMarkup(React.createElement(WitnessDetail,{
    witness:{
      witness_key:'smith_jane',
      name:'Dr. Jane Smith',
      organizations:['National Transit Institute'],
      positions:['Director'],
      appearances:[{event_id:118001,title:'Transportation infrastructure hearing',meeting_date:'2024-05-01',panel:1,committee_keys:['hspw00']}],
      documents:[row],
    },
    onSelect:()=>{},
    onHearing:()=>{},
    onCommittee:()=>{},
  }));
  for(const text of ['Dr. Jane Smith','National Transit Institute','Director','Transportation infrastructure hearing','Publisher report'])assert(witnessHtml.includes(text),`Missing in WitnessDetail: ${text}`);

  const memberHtml=renderToStaticMarkup(React.createElement(MemberDetail,{
    member:{
      bioguide_id:'S000510',
      name:'Adam Smith',
      party:'D',
      state:'WA',
      district:9,
      chamber:'house',
      official_url:'https://adamsmith.house.gov',
      terms:[{congress:118,chamber:'house',party:'D',state:'WA',district:9}],
      roster_entries:[{committee_key:'hspw00',congress:118,role:'Ranking Member'}],
      sponsored_bills:[{subject_key:'118-hr-1234',short_title:'Surface Transportation Modernization Act'}],
      hearings:[{event_id:118001,title:'Transportation infrastructure hearing',meeting_date:'2024-05-01'}],
    },
    onCommittee:()=>{},
    onHearing:()=>{},
    onSubject:()=>{},
  }));
  for(const text of ['Adam Smith','WA-9','Congressional biography','Bioguide ID','S000510','Ranking Member','H.R. 1234','Surface Transportation Modernization Act'])assert(memberHtml.includes(text),`Missing in MemberDetail: ${text}`);

  const billHtml=renderToStaticMarkup(React.createElement(SubjectDetail,{
    subject:{
      kind:'bill',
      subject_key:'118-hr-1234',
      congress:118,
      short_title:'Surface Transportation Modernization Act',
      title:'A bill to modernize surface transportation.',
      introduced_date:'2024-03-15',
      sponsor_bioguide_id:'S000510',
      sponsor_name:'Rep. Smith, Adam',
      sponsor_party:'D',
      sponsor_state:'WA',
      status:'Reported by Committee',
      latest_action_date:'2024-05-02',
      latest_action_text:'Ordered to be Reported.',
      public_law_number:'118-42',
      committees:['hspw00'],
      cbo_estimates:[{publication_id:'59999',title:'CBO Estimate for H.R. 1234',pub_date:'2024-05-10',url:'https://www.cbo.gov/publication/59999'}],
      votes:[{vote_id:'118-house-2-210',chamber:'house',roll_number:210,date:'2024-05-15',question:'On Passage',result:'Passed',yea:310,nay:110,url:'https://clerk.house.gov/evs/2024/roll210.xml'}],
      amendment_count:1,
      amendments:[{type:'HAMDT',number:99,sponsor_name:'Rep. Smith',purpose:'Bridge inspection funding'}],
      related_bills:[{subject_key:'118-s-567',relationship:'Companion bill'}],
      hearings:[{event_id:118001,title:'Transportation infrastructure hearing',meeting_date:'2024-05-01'}],
    },
    onHearing:()=>{},
    onCommittee:()=>{},
    onMember:()=>{},
    onSubject:()=>{},
  }));
  for(const text of [
    'H.R. 1234 — Surface Transportation Modernization Act',
    'Rep. Smith, Adam',
    'Public Law:',
    '118-42',
    'CBO Estimate for H.R. 1234',
    'Roll #210',
    '310–110',
    'Bridge inspection funding',
    'S. 567 (Companion bill)',
    'Congress.gov',
    'GPO GovInfo',
    'spicy-regs',
  ])assert(billHtml.includes(text),`Missing in SubjectDetail: ${text}`);
  const dashboardHtml = renderToStaticMarkup(React.createElement(SubjectDetail,{subject:{
    subject_key:'119-hr-1',kind:'bill',
    cbo_estimates:[{publication_id:'61570'},{publication_id:'111111111'}],
    floor_votes:[{vote_id:'119-senate-1-337'},{vote_id:'119-senate-1-999999'}],
  }}));
  assert.equal((dashboardHtml.match(/#\/entity\/roll-call-vote\//g) ?? []).length,1);
  assert.equal((dashboardHtml.match(/Bill and estimates on SpicyGov/g) ?? []).length,1);
  assert.match(dashboardHtml,/61570.*bill-diff\/119-hr-1.*Bill and estimates on SpicyGov/);
  assert.match(dashboardHtml,/119-senate-1-337.*Vote on SpicyGov/);
  assert(!billHtml.includes('Individual nominee details are unavailable in this release.'));
  const pendingBillHtml=renderToStaticMarkup(React.createElement(SubjectDetail,{
    subject:{kind:'bill',subject_key:'118-hr-9999',congress:118,title:'Pending bill',public_law_number:null},
  }));
  assert(!pendingBillHtml.includes('Public Law:'));
});

test('Phase-2 entity browse tabs, navigation parser, and inspector document-filter actions render cleanly',async()=>{
  const {ArchiveEntityRows,normalizeArchiveTab}=await compile('ArchiveEntityBrowse.tsx');
  const {readArchiveNavigation}=await compile('ArchiveExplorer.tsx');

  assert.equal(normalizeArchiveTab(null),'documents');
  assert.equal(normalizeArchiveTab('hearings'),'hearings');
  assert.equal(normalizeArchiveTab('meetings'),'hearings');
  assert.equal(normalizeArchiveTab('committees'),'committees');
  assert.equal(normalizeArchiveTab('witnesses'),'witnesses');
  assert.equal(normalizeArchiveTab('members'),'members');
  assert.equal(normalizeArchiveTab('subjects'),'subjects');
  assert.equal(normalizeArchiveTab('bills'),'subjects');

  const counts={meetings:12,committees:8,witnesses:34,members:535,bills:100,nominations:25};

  const parsed=readArchiveNavigation('?tab=hearings&chamber=house&hearing=118001&subject_kind=bills');
  assert.equal(parsed.tab,'hearings');
  assert.equal(parsed.chamber,'house');
  assert.equal(parsed.hearing,'118001');
  assert.equal(parsed.subjectKind,'bills');

  const commonCallbacks={
    onInspectHearing:()=>{},
    onInspectCommittee:()=>{},
    onInspectWitness:()=>{},
    onInspectMember:()=>{},
    onInspectSubject:()=>{},
  };
  const hearingsListHtml=renderToStaticMarkup(React.createElement(ArchiveEntityRows,{
    tab:'hearings',
    rows:[{event_id:118001,congress:118,chamber:'house',committee_keys:['hspw00'],title:'Transportation infrastructure hearing',meeting_date:'2024-05-01',list_rows:[0],witnesses:[{}]}],
    ...commonCallbacks,
  }));
  assert(hearingsListHtml.includes('Transportation infrastructure hearing'));
  assert(hearingsListHtml.includes('>1 document</a>') && hearingsListHtml.includes('1 witness'));
  assert(hearingsListHtml.includes('?tab=hearings&amp;hearing=118001'));

  const committeesListHtml=renderToStaticMarkup(React.createElement(ArchiveEntityRows,{
    tab:'committees',
    rows:[{committee_key:'hspw00',chamber:'house',type:'standing',current_name:'House Committee on Transportation and Infrastructure',doc_count:42,hearing_count:5}],
    ...commonCallbacks,
  }));
  assert(committeesListHtml.includes('House Committee on Transportation and Infrastructure'));
  assert(committeesListHtml.includes('?tab=documents&amp;committee=hspw00') && committeesListHtml.includes('Find documents'));

  const witnessesListHtml=renderToStaticMarkup(React.createElement(ArchiveEntityRows,{
    tab:'witnesses',
    rows:[{kind:'person',key:'smith_jane',label:'Dr. Jane Smith',organizations:['National Transit Institute'],positions:['Director'],hearing_count:1,document_count:2}],
    ...commonCallbacks,
  }));
  assert(witnessesListHtml.includes('Dr. Jane Smith'));
  assert(witnessesListHtml.includes('2 documents'));
  assert(witnessesListHtml.includes('1 listed hearing'));

  const membersListHtml=renderToStaticMarkup(React.createElement(ArchiveEntityRows,{
    tab:'members',
    rows:[{bioguide_id:'S000510',name:'Adam Smith',party:'D',state:'WA',district:9,chamber:'house',terms:[{}],list_rows:[0]}],
    ...commonCallbacks,
  }));
  assert(membersListHtml.includes('Adam Smith'));
  assert(membersListHtml.includes('WA-9'));

  const subjectsListHtml=renderToStaticMarkup(React.createElement(ArchiveEntityRows,{
    tab:'subjects',
    rows:[{subject_key:'118-hr-1234',kind:'bill',congress:118,short_title:'Surface Transportation Modernization Act',sponsor_name:'Rep. Smith, Adam',list_rows:[0]}],
    ...commonCallbacks,
  }));
  assert(subjectsListHtml.includes('H.R. 1234 — Surface Transportation Modernization Act'));

  const inspectorHtml=renderToStaticMarkup(React.createElement(HearingDetail,{
    meeting:{event_id:118001,title:'Transportation infrastructure hearing'},
    onSelect:()=>{},
    onCommittee:()=>{},
    onSubject:()=>{},
    onWitness:()=>{},
    onMember:()=>{},
    onFilterDocuments:()=>{},
  }));
  assert(inspectorHtml.includes('Find related documents'));

  const multiVersionRowsHtml=renderToStaticMarkup(React.createElement(ArchiveRows,{
    rows:[{...row,format:'other',version_keys:['vk1']}],
    onSelect:()=>{},
  }));
  assert(multiVersionRowsHtml.includes('Other file type (PDF)'));
  assert(multiVersionRowsHtml.includes('Multiple versions'));

  const dedupRecoveryHtml=render({
    document:{...row,saved_kind:'recovery'},
    detail,
    sources:[{url:'https://publisher.test/report',posted:'2024-01-01',first_seen:'2024-01-02'}],
    recoveries:[{kind:'recovered_document',body:new Uint8Array(32).fill(17),suffix:'.gz',bytes:50,imported_at:'2024-01-03'}],
  });
  assert(dedupRecoveryHtml.includes('Recovered document (saved copy above)'));
  assert(dedupRecoveryHtml.includes('Archival verification metadata'));
  assert(dedupRecoveryHtml.includes('First seen 2024-01-02'));
  assert(dedupRecoveryHtml.includes('(Report.pdf)'));
});

test('meeting outcomes stay separate from publisher notices and older evidence',()=>{
  const renderMeeting=meeting=>renderToStaticMarkup(React.createElement(HearingDetail,{meeting:{event_id:1,title:'Dated hearing',meeting_date:'2025-02-01',status:'Scheduled',...meeting},onSelect:()=>{}}));
  const scheduled=renderMeeting({outcome:'unknown',outcome_reason:'Only a schedule is available.'});
  assert(scheduled.includes('Publisher status: Scheduled'));
  assert(scheduled.includes('Outcome: unknown'));
  const held=renderMeeting({status:'Canceled',publisher_status:'Canceled',outcome:'held',outcome_basis:'printed_hearing',outcome_source_reference:'CHRG-119hhrg1',publisher_status_observations:[{source:'congress_gov',status:'Canceled',meeting_date:'2025-02-01'},{source:'house_xml',status:'Scheduled',meeting_date:'2025-02-08'}]});
  for(const value of ['Publisher status: Canceled','Outcome: held','CHRG-119hhrg1','congress_gov: Canceled','house_xml: Scheduled'])assert(held.includes(value),value);
  assert(renderMeeting({outcome:'canceled'}).includes('Outcome: canceled'));
  assert(renderMeeting({}).includes('Outcome: evidence unavailable in this release'));
});

test('WitnessDetail renders parenthetical retirement credentials, on_behalf_of, and withholds conflicting Member identifiers',()=>{
  const retiredHtml=renderToStaticMarkup(React.createElement(WitnessDetail,{
    witness:{
      witness_key:'janes_william',
      name:'William H. Janes',
      rank:'Colonel',
      credentials:'(U.S. Army, Ret.)',
      appearances:[{event_id:110001,title:'Defense oversight',position:'Counsel',organization:'Veterans League',on_behalf_of:'Military Retirees Association'}],
    },
    onHearing:()=>{},
  }));
  assert(retiredHtml.includes('<h2>Colonel William H. Janes (U.S. Army, Ret.)</h2>'));
  assert(!retiredHtml.includes('Janes, (U.S. Army'));
  assert.match(retiredHtml, /<strong>Counsel<\/strong><span>Veterans League<\/span><span>On behalf of Military Retirees Association<\/span>/);

  const matchedMemberHtml=renderToStaticMarkup(React.createElement(WitnessDetail,{
    witness:{
      witness_key:'matched_member',preparedIdentity:{attribution:'held'},
      name:'Gus Bilirakis',
      witness_type:'member_appearance',
      bioguide_id:'B00O257',
      matched_bioguide_id:'B001257',
      match_basis:'name_chamber',
      appearances:[{event_id:118200,title:'Members Day'}],
    },
    onMember:()=>{},
  }));
  assert(!matchedMemberHtml.includes('View member profile') && !matchedMemberHtml.includes('B001257'));
  assert(matchedMemberHtml.includes('Members Day'));
  const verified=renderToStaticMarkup(React.createElement(WitnessDetail,{
    witness:{witness_key:'member',name:'Gus Bilirakis',matched_bioguide_id:'B001257',match_basis:'name_chamber',
      preparedIdentity:{attribution:'verified',entities:[],witnessDecisions:[]}},onMember:()=>{},
  }));
  assert(verified.includes('View member profile') && verified.includes('Member matched by name.'));
  assert(!matchedMemberHtml.includes('B00O257'));
});

test('WitnessDetail keeps an approved publisher link separate from shared registry claims',()=>{
  const witness={witness_key:'f57b641b50cef503',name:'Chris Van Hollen',person_key:'V000128',
    bioguide_id:'V000128',matched_bioguide_id:'V000128',match_basis:'publisher_id'};
  const render=(attribution,publisherMember)=>renderToStaticMarkup(React.createElement(WitnessDetail,{
    witness:{...witness,preparedIdentity:{attribution,publisherMember,entities:[],witnessDecisions:[]}},
    onMember:()=>{},
  }));
  const approved=render('partial','V000128');
  assert.match(approved,/View member profile/);
  assert.doesNotMatch(approved,/Member matched by name/);
  for(const html of [render('partial'),render('partial','V000129'),render('held','V000128')])
    assert.doesNotMatch(html,/View member profile/);
});

test('ct-960v and ct-ha10: retained Congress.gov no_longer_listed badges, person links, and PersonDetail render cleanly',async()=>{
  const {readArchiveNavigation}=await compile('ArchiveExplorer.tsx');
  const nav=readArchiveNavigation('?person=aa11bb22cc33dd44');
  assert.equal(nav.person,'aa11bb22cc33dd44');

  const hearingHtml=renderToStaticMarkup(React.createElement(HearingDetail,{
    meeting:{
      event_id:118800,
      title:'Grid Reliability Hearing',
      meeting_date:'2024-05-01',
      subjects:[
        {subject_key:'118-hr-100',short_title:'Clean Grid Act'},
        {subject_key:'118-pn-50',citation:'PN50',title:'Jane Nominee',listing_status:'no_longer_listed',unlisted_since:'2026-10-25'},
      ],
      unlisted_subjects:[
        {subject_key:'118-pn-50',last_listed_on:'2026-10-20',unlisted_since:'2026-10-25'},
      ],
      document_references:[
        {collection:'meeting_documents',ordinal:1,name:'Dropped Report',role:'Support Document',format:'PDF',url:'https://www.banking.senate.gov/dropped.pdf',listing_status:'no_longer_listed',unlisted_since:'2026-10-25'},
      ],
      witnesses:[
        {witness_key:'w_carter',person_key:'aa11bb22cc33dd44',name:'Robert Carter',organization:'Wind Association',position:'Counsel',listing_status:'no_longer_listed',unlisted_since:'2026-10-25'},
      ],
    },
    onWitness:()=>{},
    onPerson:()=>{},
    onSubject:()=>{},
  }));
  assert(hearingHtml.includes('No longer listed by Congress.gov since 2026-10-25'));
  assert(hearingHtml.includes('All appearances'));

  const witnessHtml=renderToStaticMarkup(React.createElement(WitnessDetail,{
    witness:{
      witness_key:'w_carter',
      person_key:'aa11bb22cc33dd44',
      name:'Robert Carter',
      organizations:['Wind Association'],
      positions:['Counsel'],
      listing_status:'no_longer_listed',
      unlisted_since:'2026-10-25',
      appearances:[{witness_key:'w_carter',event_id:118800,title:'Grid Reliability Hearing',meeting_date:'2024-05-01',listing_status:'no_longer_listed',unlisted_since:'2026-10-25'}],
      documents:[],
    },
    onHearing:()=>{},
    onPerson:()=>{},
  }));
  assert(witnessHtml.includes('No longer listed by Congress.gov since 2026-10-25'));
  assert(witnessHtml.includes('Person page'));

  assert(PersonDetail,'PersonDetail exported from ArchiveDetail.tsx');
  const personHtml=renderToStaticMarkup(React.createElement(PersonDetail,{
    person:{
      person_key:'aa11bb22cc33dd44',
      name:'Dr. José O’Reilly-Smith',
      name_variants:['Dr. José O’Reilly-Smith','OReilly Smith, Jose'],
      organization:'The Brookings Institution',
      organizations:['The Brookings Institution','brookings institution.'],
      positions:['Senior Fellow','Director'],
      grouping_basis:'name_organization',
      appearance_count:3,
      hearing_count:3,
      first_seen_date:'2003-09-23',
      last_seen_date:'2009-12-09',
      redirectedFrom:'0011223344556677',
      appearances:[
        {witness_key:'w1',event_id:901,title:'Hearing 901',meeting_date:'2024-05-01',name:'Dr. José O’Reilly-Smith',organization:'The Brookings Institution',position:'Senior Fellow',listing_status:'listed'},
        {witness_key:'w2',event_id:902,title:'Hearing 902',meeting_date:'2024-06-15',name:'OReilly Smith, Jose',organization:'brookings institution.',position:'Director',listing_status:'no_longer_listed',unlisted_since:'2026-10-25'},
        {witness_key:'w3',event_id:null,package_id:'CHRG-111shrg57186',name:'Dr. José O’Reilly-Smith',organization:'The Brookings Institution',position:'Senior Fellow',listing_status:'listed'},
      ],
      documents:[row],
    },
    onSelect:()=>{},
    onHearing:()=>{},
    onWitness:()=>{},
    onMember:()=>{},
    onPerson:()=>{},
  }));
  for(const text of [
    'Dr. José O’Reilly-Smith',
    'OReilly Smith, Jose',
    'The Brookings Institution',
    'Senior Fellow',
    'Appearances recorded:',
    '2003-09-23 to 2009-12-09',
    'https://www.govinfo.gov/app/details/CHRG-111shrg57186',
    'normalized name and organization',
    '0011223344556677',
    'No longer listed by Congress.gov since 2026-10-25',
    'Publisher report',
    'public',
    '/issues',
  ])assert(personHtml.includes(text),`Missing in PersonDetail: ${text}`);
});

test('PersonDetail places an archived statement under its member statement and retains unassigned files',async()=>{
  const {JSDOM}=await import('jsdom');
  const hearingUrl='https://www.banking.senate.gov/hearings/2012/03/01/the-semiannual-monetary-policy-report-to-the-congress';
  const publisherUrl='https://www.banking.senate.gov/download/030112johnson-statement';
  const statementKey='4b1ad6fee5b7d55c';
  const statement={list_row:2011,filename:'030112JohnsonStatement.pdf',format:'pdf',
    document_kind:['member-statement'],meeting_keys:[],witness_keys:[statementKey]};
  const html=renderToStaticMarkup(React.createElement(PersonDetail,{
    person:{
      person_key:'J000177',bioguide_id:'J000177',name:'Tim Johnson',grouping_basis:'bioguide',
      appearances:[{witness_key:statementKey,witness_type:'member_statement',occasion:'page:26173127acbd0fd1',
        page_url:hearingUrl,
        panel:'Majority Statements',statement_document_urls:[publisherUrl],
        statement_document_reviews:[{url:publisherUrl,status:'corroborated'}]}],
      documents:[statement,statement,{list_row:2012,filename:'DifferentStatement.pdf',format:'pdf',
        document_kind:['member-statement'],meeting_keys:[],witness_keys:[]}],
    },
    onSelect:()=>{},onWitness:()=>{},
  }));
  const dom=new JSDOM(html);
  try{
    const document=dom.window.document;
    const section=document.querySelector('[aria-label="Member statements"]');
    const role=section.querySelector(`[data-witness-appearance="${statementKey}"]`);
    const archived=role.querySelector('[data-witness-document="2011"]');
    assert.equal(archived.textContent,'Read member statement');
    assert.equal(archived.getAttribute('data-witness-document-title'),'030112JohnsonStatement.pdf');
    assert.equal(role.querySelector('button.archive-hearing-appearance-link').textContent,'Member statement');
    assert.equal(role.querySelector(`a[href="${hearingUrl}"]`).textContent,'Committee hearing page');
    assert.equal(section.querySelectorAll(`a[href="${hearingUrl}"]`).length,1);
    assert.equal(role.querySelector(`a[href="${publisherUrl}"]`).textContent,'Publisher statement');
    assert.equal(document.querySelectorAll('[data-witness-document="2011"]').length,1);
    const other=document.querySelector('[aria-label="Other documents"]');
    assert.deepEqual([...other.querySelectorAll('[data-witness-document]')].map(el=>el.dataset.witnessDocument),['2012']);
  }finally{dom.window.close();}
});

test('Compact PersonDetail keeps five cards of each kind and coalesces a hearing with both roles',async()=>{
  const {JSDOM}=await import('jsdom');
  const appearances=Array.from({length:6},(_,i)=>({event_id:100+i,witness_key:`appearance-${i}`}));
  const statements=Array.from({length:6},(_,i)=>({event_id:i===0?102:200+i,witness_key:`statement-${i}`,
    witness_type:'member_statement'}));
  const html=renderToStaticMarkup(React.createElement(PersonDetail,{
    person:{person_key:'J000177',name:'Tim Johnson',appearances:[...appearances,...statements]},
    compact:true,onWitness:()=>{},
  }));
  const dom=new JSDOM(html);
  try{
    const document=dom.window.document;
    const cards=[...document.querySelectorAll('[data-witness-hearing]')];
    assert.deepEqual(cards.map(card=>card.dataset.witnessHearing),['100','101','102','103','104','201','202','203','204']);
    const shared=document.querySelector('[data-witness-hearing="102"]');
    assert.deepEqual([...shared.querySelectorAll('[data-witness-appearance]')].map(role=>role.dataset.witnessAppearance),
      ['appearance-2','statement-0']);
    const roleLabels=[...document.querySelectorAll('[data-witness-appearance] button.archive-hearing-appearance-link')]
      .map(button=>button.textContent);
    assert.equal(roleLabels.filter(label=>label==='Appearance').length,5);
    assert.equal(roleLabels.filter(label=>label==='Member statement').length,5);
  }finally{dom.window.close();}
});

test('cat2-pkk1 and P0-3b UI: military rank/credentials, MODS witness stubs, partitioned nominations & compact activities, suspect row dates, bare UUID cards, and retired version filenames',async()=>{
  const {RemovedDocumentNotice}=await compile('ArchiveExplorer.tsx');

  // P0-3b UI: PersonDetail & WitnessDetail render military rank, recorded ranks, and credentials.
  const genPersonHtml=renderToStaticMarkup(React.createElement(PersonDetail,{
    person:{
      person_key:'pk_nakasone',
      name:'Paul M. Nakasone',
      rank:'General',
      ranks:['General','Lieutenant General'],
      credentials:'USA',
      organizations:['Department of Defense'],
      positions:['Commander, U.S. Cyber Command'],
      grouping_basis:'name_organization',
      appearances:[
        {witness_key:'w1',event_id:501,title:'Cyber Posture Hearing',meeting_date:'2024-03-05',name:'Paul M. Nakasone',rank:'General',position:'Commander',organization:'DoD'},
      ],
      documents:[],
    },
  }));
  assert(genPersonHtml.includes('<h2>General Paul M. Nakasone</h2>'),genPersonHtml);
  assert(genPersonHtml.includes('Lieutenant General'),genPersonHtml);
  assert(genPersonHtml.includes('USA'),genPersonHtml);

  // P0-1 UI & P0-3b UI: WitnessDetail renders credentials and never emits trailing "Hearing " stub when event_id is null.
  const modsWitnessHtml=renderToStaticMarkup(React.createElement(WitnessDetail,{
    witness:{
      witness_key:'a62c806895c31d8e',
      name:'Michael L. Kussman',
      credentials:'M.D., M.S. MACP',
      organizations:['U.S. Department of Veterans Affairs'],
      positions:['Under Secretary for Health'],
      appearances:[
        {event_id:null,package_id:'CHRG-110shrg40547',meeting_title:'- HEARING ON PENDING LEGISLATIVE',meeting_date:'2007-11-06',committee_keys:['ssva00']},
        {event_id:null,package_id:null,meeting_title:null},
      ],
      documents:[],
    },
  }));
  assert(modsWitnessHtml.includes('M.D., M.S. MACP'),modsWitnessHtml);
  assert(modsWitnessHtml.includes('HEARING ON PENDING LEGISLATIVE'),modsWitnessHtml);
  assert(!modsWitnessHtml.includes('>Hearing <'),modsWitnessHtml);

  // P1-7 UI: Partitioned nomination links to /1022/10 and renders committee_activities in both compact and full modes.
  const nomSubject={
    nomination_id:'119-pn-1022-10',
    kind:'nomination',
    congress:119,
    description:'Mark Cruz, of Oregon, to be Director of the Indian Health Service',
    committees:[],
    committee_activities:[
      {system_code:'slia00',activities:[
        {name:'Referred To',date:'2025-06-02'},
        {name:'Reported By',date:'2025-07-22T14:47:05Z'},
      ]},
    ],
    floor_votes:[{vote_id:'119-s-1-200',date:'2025-09-10',result:'Confirmed'}],
  };
  const fullNomHtml=renderToStaticMarkup(React.createElement(SubjectDetail,{subject:nomSubject,onCommittee:()=>{}}));
  assert(fullNomHtml.includes('href="https://www.congress.gov/nomination/119th-congress/1022/10"'),fullNomHtml);
  assert(fullNomHtml.includes('Senate Indian Affairs'),fullNomHtml);
  assert(fullNomHtml.includes('Reported By'),fullNomHtml);
  assert(fullNomHtml.includes('2025-07-22T14:47:05Z'),fullNomHtml);
  const compactNomHtml=renderToStaticMarkup(React.createElement(SubjectDetail,{subject:nomSubject,compact:true,onCommittee:()=>{}}));
  assert(compactNomHtml.includes('Reported By'),compactNomHtml);
  assert(compactNomHtml.includes('Senate Indian Affairs'),compactNomHtml);

  // P1-6 UI & P2-9 UI: ArchiveRows badges suspect dates and replaces bare UUID primary titles with contextual labels.
  const suspectAndUuidRowsHtml=renderToStaticMarkup(React.createElement(ArchiveRows,{
    rows:[
      {...row,list_row:295289,title:'Bisignano Nomination',date_kind:'captured',first_captured:'2025-03-25',document_date:'2031-01-19',congress:119},
      {...row,list_row:7870,title:'Nathan Law Testimony',date_kind:'captured',first_captured:'2019-09-27',document_date:'1901-09-26',congress:116},
      {...row,list_row:31505,title:null,filename:'B9D24D45-9CB8-4A1C-AF4B-0429CF06BB2C',format:'pdf',congress:116,committee_keys:['ssva00'],document_date:'2020-03-03'},
    ],
    onSelect:()=>{},
  }));
  assert(suspectAndUuidRowsHtml.includes('2031-01-19 (read from the filename; likely misread)'),suspectAndUuidRowsHtml);
  assert(suspectAndUuidRowsHtml.includes('1901-09-26 (read from the filename; likely misread)'),suspectAndUuidRowsHtml);
  assert(!suspectAndUuidRowsHtml.includes('<strong>B9D24D45-9CB8-4A1C-AF4B-0429CF06BB2C</strong>'),suspectAndUuidRowsHtml);
  assert(!suspectAndUuidRowsHtml.includes('B9D24D45-9CB8-4A1C-AF4B-0429CF06BB2C'),suspectAndUuidRowsHtml);

  // F5 UI: RemovedDocumentNotice renders human-readable part filenames rather than raw 16-hex keys.
  const removedHtml=renderToStaticMarkup(React.createElement(RemovedDocumentNotice,{
    removed:{
      key:'cb0383af1fd10c1e',
      lastRelease:'ede659a056c04ce0c4f51c70b6848b4eaf1db1a2a2fa8aee04076973e2a1a450',
      lastFilename:'CHRG-115hhrg24725.pdf',
      versions:['58cc6f3f89fac200','a7b7aa76c6268c40'],
      versionItems:[
        {key:'58cc6f3f89fac200',label:'CHRG-115hhrg24725-pt1.pdf'},
        {key:'a7b7aa76c6268c40',label:'CHRG-115hhrg24725-pt2.pdf'},
      ],
    },
  }));
  assert(removedHtml.includes('href="?tab=documents&amp;key=58cc6f3f89fac200">CHRG-115hhrg24725-pt1.pdf</a>'),removedHtml);
  assert(removedHtml.includes('href="?tab=documents&amp;key=a7b7aa76c6268c40">CHRG-115hhrg24725-pt2.pdf</a>'),removedHtml);

  // NIT 1: HearingDetail publisherDocuments gives distinct keys to listed vs retained no_longer_listed ordinal-1 refs.
  const consoleErrors=[];
  const origConsoleError=console.error;
  console.error=(...args)=>{consoleErrors.push(args.join(' '));};
  let dupOrdHearingHtml='';
  try{
    dupOrdHearingHtml=renderToStaticMarkup(React.createElement(HearingDetail,{
      meeting:{
        event_id:999,
        congress:118,
        chamber:'house',
        title:'Retained Ordinal Collision Test',
        committees:[],
        sittings:[],
        coverage:[],
        witnesses:[],
        subjects:[],
        transcripts:[],
        videos:[],
        documents:[],
        document_references:[
          {collection:'meetingDocuments',ordinal:1,url:'https://docs.house.gov/current-1.pdf',name:'Current Ordinal 1',listing_status:'listed'},
          {collection:'meetingDocuments',ordinal:1,url:'https://docs.house.gov/dropped-1.pdf',name:'Dropped Ordinal 1',listing_status:'no_longer_listed',last_listed_on:'2026-10-20',unlisted_since:'2026-10-25'},
        ],
      },
    }));
  }finally{
    console.error=origConsoleError;
  }
  assert(dupOrdHearingHtml.includes('Current Ordinal 1')&&dupOrdHearingHtml.includes('Dropped Ordinal 1'),dupOrdHearingHtml);
  assert(!consoleErrors.some(msg=>msg.includes('Encountered two children with the same key')),consoleErrors.join('\n'));

  // ct-lvdf: OrganizationDetail, witness/hearing/person org links, and Organizations browse tab.
  const {OrganizationDetail}=await compile('ArchiveDetail.tsx');
  const {ArchiveEntityRows,normalizeArchiveTab,visibleArchiveTabs}=await compile('ArchiveEntityBrowse.tsx');
  assert.equal(normalizeArchiveTab('organizations'),'organizations');
  assert.equal(normalizeArchiveTab('org'),'organizations');
  assert(!visibleArchiveTabs({witnesses:5}).some(t=>t.key==='organizations'));
  assert(visibleArchiveTabs({witnesses:5,organizations:2}).some(t=>t.key==='organizations'));
  const orgObj={
    org_id:'e5b88f10d3d5a5ea',
    display_name:'Transit Lab',
    kind:'think_tank',
    taxonomy_parent:'research',
    taxonomy_category:'think_tank_and_university',
    parent_org_id:'1111222233334444',
    parent_org:{org_id:'1111222233334444',display_name:'National Policy Institute'},
    child_orgs:[{org_id:'2222333344445555',display_name:'Transit Lab West'}],
    appearance_count:1,
    organization_ids:[{scheme:'wikidata',value:'Q7834918'}],
    appearances:[{witness_key:'wk-alice',witness_name:'Alice Smith',event_id:'118001',meeting_title:'Transit Hearing',meeting_date:'2024-03-10',field:'organization',raw_text:'The Transit Lab, Inc.',position:'Director',committee_keys:['hsag00']}],
    documents:[row],
    redirected_from:'0000aaaa1111bbbb',
  };
  const orgHtml=renderToStaticMarkup(React.createElement(OrganizationDetail,{
    organization:orgObj,
    onSelect:()=>{},
    onHearing:()=>{},
    onWitness:()=>{},
    onCommittee:()=>{},
    onOrganization:()=>{},
    onFilterDocuments:()=>{},
  }));
  for(const text of ['Transit Lab','0000aaaa1111bbbb','Research — Think Tank','Wikidata','Q7834918','National Policy Institute','Transit Lab West','Alice Smith','The Transit Lab, Inc.','Transit Hearing','Find related documents']){
    assert(orgHtml.includes(text),`Missing in OrganizationDetail: ${text}`);
  }
  const browseOrgsHtml=renderToStaticMarkup(React.createElement(ArchiveEntityRows,{
    tab:'organizations',
    rows:[orgObj,{org_id:'ffffff1111222233',display_name:'EPA',kind:'government',taxonomy_parent:'bureaucrat',taxonomy_category:'bureaucrat'}],
    onInspectHearing:()=>{},
    onInspectCommittee:()=>{},
    onInspectWitness:()=>{},
    onInspectOrganization:()=>{},
    onInspectMember:()=>{},
    onInspectSubject:()=>{},
  }));
  assert(orgHtml.includes('>Think tank</p>') && orgHtml.indexOf('Research — Think Tank') > orgHtml.indexOf('Cite or verify this record'));
  assert(browseOrgsHtml.includes('Government') && !browseOrgsHtml.includes('bureaucrat') && !browseOrgsHtml.includes('think_tank'));
  assert(browseOrgsHtml.includes('Transit Lab')&&browseOrgsHtml.includes('e5b88f10d3d5a5ea')&&!browseOrgsHtml.includes('wikidata:Q7834918') && browseOrgsHtml.includes('?tab=organizations&amp;org=e5b88f10d3d5a5ea'),browseOrgsHtml);

  const witnessOrgHtml=renderToStaticMarkup(React.createElement(WitnessDetail,{
    witness:{witness_key:'wk-alice',name:'Alice Smith',organization:'Transit Lab',org_links:[{org_id:'e5b88f10d3d5a5ea',display_name:'Transit Lab',raw_text:'Transit Lab'}],appearances:[]},
    onOrganization:()=>{},
  }));
  assert(witnessOrgHtml.includes('<button')&&witnessOrgHtml.includes('Transit Lab'),witnessOrgHtml);

  const hearingOrgHtml=renderToStaticMarkup(React.createElement(HearingDetail,{
    meeting:{event_id:'118001',congress:118,chamber:'house',title:'Transit Hearing',committees:[],sittings:[],coverage:[],witnesses:[{witness_key:'wk-alice',name:'Alice Smith',organization:'Transit Lab',org_links:[{org_id:'e5b88f10d3d5a5ea',display_name:'Transit Lab'}]}],subjects:[],transcripts:[],videos:[],documents:[]},
    onWitness:()=>{},
    onOrganization:()=>{},
  }));
  assert(hearingOrgHtml.includes('Transit Lab')&&hearingOrgHtml.includes('archive-measure-pill'),hearingOrgHtml);
});

test('Wave 2 renders citable receipt cards, verified SpicyGov links, accountability view, and passage search boundaries',async()=>{
  const relId='efd7973e200f05a15c5f9d732d343a3b2bab1ac88915d15b7053cba096d8943c';
  const docHtml=render({
    releaseId:relId,
    detailShard:{name:'detail-00001.parquet',rowStart:1000},
    document:{...row,measure_keys:['119-hr-475','119-pn-730-2']},
    detail,
    sources:[],
    recoveries:[],
  });
  for(const expected of [
    'Citable Receipt',
    'Copy DuckDB SQL',
    relId,
    '1111111111111111',
    'links.parquet',
    'file_row_number=true',
    'detail-00001.parquet',
    'd.file_row_number + 1000 = k.list_row',
    'Explore on SpicyGov →',
    '#/entity/bill-diff/119-hr-475',
  ]){
    assert(docHtml.includes(expected),`Missing in ArchiveDetail: ${expected}`);
  }
  assert(!docHtml.includes('Diff in DeltaTrack'),'DeltaTrack static diff URL must not be emitted without a verified diff route');
  assert(!/href="https:[^"]*spicygov[^"]*119-pn-730-2/.test(docHtml),'Nominations must not emit SpicyGov bill links');

  const hearingHtml=renderToStaticMarkup(React.createElement(HearingDetail,{
    releaseId:relId,
    rawBase:'https://congressional-data.spicygov.ai/',
    meeting:{event_id:'119508',congress:119,chamber:'house',title:'Oversight Hearing',committees:[],sittings:[],coverage:[],witnesses:[],subjects:[{subject_key:'119-hr-475',bill_id:'119-hr-475'}],transcripts:[{package_id:'CHRG-119hhrg65790'}],videos:[],documents:[]},
  }));
  for(const expected of ['Citable Receipt',relId,'119508','meetings.parquet','Explore on SpicyGov →','#/entity/hearing-video/CHRG-119hhrg65790']){
    assert(hearingHtml.includes(expected),`Missing in HearingDetail: ${expected}`);
  }
  assert(!hearingHtml.includes('Diff in DeltaTrack'));

  const {OrganizationDetail}=await compile('OrganizationDetail.tsx');
  const orgReceiptHtml=renderToStaticMarkup(React.createElement(OrganizationDetail,{
    releaseId:relId,
    rawBase:'https://congressional-data.spicygov.ai/',
    organization:{org_id:'e5b88f10d3d5a5ea',display_name:'EPA',organization_ids:[{scheme:'wikidata',value:'Q460173'},{scheme:'fr_agency',value:'145'}],appearances:[],documents:[]},
  }));
  for(const expected of ['Citable Receipt',relId,'e5b88f10d3d5a5ea','organizations.parquet']){
    assert(orgReceiptHtml.includes(expected),`Missing in OrganizationDetail: ${expected}`);
  }
  assert.ok(orgReceiptHtml.includes('#/entity/federal-agency/urn%3Aref%3Afederal-register-agency%3A145'));

  const {AccountabilityView}=await compile('AccountabilityView.tsx');
  const accHtml=renderToStaticMarkup(React.createElement(AccountabilityView,{
    data:{
      availability:{retiredLinks:'ready',removedOn:'ready',recoveries:'ready'},
      counts:{removedOn:1,hidden:0,retiredRedirected:1,retiredRemoved:1,recoveredOnly:1,withIdentityNote:1,multiEdition:1},
      total:4,
      rows:[
        {churn_kind:'removed_on',list_row:0,document:{...row,title:'Page not found'},removed_on:'2025-03-01',recoveries:[],edition_count:0},
        {churn_kind:'retired_redirected',link_key:'aaaa1111bbbb2222',successor_key:'cccc3333dddd4444',last_release_id:'0'.repeat(64),last_filename:'Old.pdf',address_versions:[]},
        {churn_kind:'recovered_only',list_row:1,document:{...row,list_row:1,saved_kind:'recovery'},recoveries:[{kind:'recovered_document',identity_note:'Authored provenance note'}],has_identity_note:true,edition_count:0},
        {churn_kind:'multi_edition',list_row:2,document:{...row,list_row:2},version_keys:['ed-1','ed-2'],edition_count:2,recoveries:[]},
      ],
    },
    kindFilter:'all',
    onKindFilter:()=>{},
    onSelect:()=>{},
    onNavigateKey:()=>{},
    offset:0,
    pageSize:30,
    onOffsetChange:()=>{},
  }));
  assert.match(accHtml,/class="archive-row-context">[^<]*Publisher error page<\/span>/);
  assert(!accHtml.includes('class="archive-row-format">Publisher error page'));
  for(const expected of ['Removed from hearing page','Archive address replaced','Open replacement document','?tab=documents&amp;key=cccc3333dddd4444','Recovered document','Authored provenance note','2 linked editions','Subscribe to changes']){
    assert(accHtml.includes(expected),`Missing in AccountabilityView: ${expected}`);
  }

  const {GuidedRecipesBar,PassageResults,TopOrganizationsResults,normalizeSearchMode}=await compile('PassageSearchResults.tsx');
  const {normalizeArchiveTab}=await compile('ArchiveEntityBrowse.tsx');
  assert.equal(normalizeArchiveTab('accountability'),'accountability');
  assert.equal(normalizeSearchMode('passages'),'passages');

  const recipesHtml=renderToStaticMarkup(React.createElement(GuidedRecipesBar,{
    mode:'metadata',
    currentQuery:'',
    onSelectMode:()=>{},
    onRunRecipe:()=>{},
    onOpenAccountability:()=>{},
  }));
  for(const expected of ['Find passages about artificial intelligence','Who testified about energy?','Find a removed or recovered document']){
    assert(recipesHtml.includes(expected),`Missing recipe: ${expected}`);
  }

  const zeroPassagesHtml=renderToStaticMarkup(React.createElement(PassageResults,{
    data:{state:'ready',origin:'https://spicyengine.45.55.61.191.sslip.io',query:'unobtainium',mode:'hybrid',releaseId:relId,releaseMismatch:false,total:0,hasMore:false,tookMs:12,results:[]},
    activeReleaseId:relId,
    onOpenKey:()=>{},
    onRetry:()=>{},
    onSwitchToMetadata:()=>{},
  }));
  assert(zeroPassagesHtml.includes('No indexed passages matched'));
  assert(zeroPassagesHtml.includes('Search titles and filenames'));

  const unreachableHtml=renderToStaticMarkup(React.createElement(PassageResults,{
    data:{state:'unavailable',origin:'https://spicyengine.45.55.61.191.sslip.io',query:'appropriations',mode:'hybrid',releaseId:null,releaseMismatch:false,total:0,hasMore:false,tookMs:null,results:[],reason:'Failed to fetch'},
    activeReleaseId:relId,
    onOpenKey:()=>{},
    onRetry:()=>{},
    onSwitchToMetadata:()=>{},
  }));
  assert(unreachableHtml.includes('Full-text results couldn’t load in Explorer') && unreachableHtml.includes('Open full-text results on SpicyEngine'));
  assert(unreachableHtml.includes('Retry text search'));

  const topOrgsHtml=renderToStaticMarkup(React.createElement(TopOrganizationsResults,{
    data:{state:'ready',topic:'artificial intelligence',matchedDocuments:3,matchedHearings:2,totalOrgs:1,rows:[{org_id:'org-ai',display_name:'AI Policy Lab',taxonomy_parent:'research',taxonomy_category:'think_tank',matching_appearances:4,matching_hearings:2,sample_hearings:['AI Oversight Hearing']}]},
    onInspectOrganization:()=>{},
    onSwitchToMetadata:()=>{},
  }));
  assert(topOrgsHtml.includes('AI Policy Lab')&&topOrgsHtml.includes('4 matching witness listings'));
});

test('Wave 2 ArchiveExplorer triggers subjects load after switching from accountability tab, starts passage search before archive info loads, and hides unsupported activeFilters pills',async()=>{
  const {JSDOM}=await import('jsdom');
  const {createRoot}=await import('react-dom/client');
  const {act}=React;
  const dom=new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>',{url:'https://archive.test/congressional-tech/archive/'});
  const prevWindow=globalThis.window,prevDocument=globalThis.document,prevFetch=globalThis.fetch,prevActEnv=globalThis.IS_REACT_ACT_ENVIRONMENT;
  globalThis.window=dom.window;
  globalThis.document=dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT=true;
  const {Workspace,readArchiveNavigation}=await compile('ArchiveExplorer.tsx');

  try{
    const listEntitiesCalls=[];
    const fetchCalls=[];
    const relId='efd7973e200f05a15c5f9d732d343a3b2bab1ac88915d15b7053cba096d8943c';
    let resolveInfo;
    const infoPromise=new Promise(res=>{resolveInfo=res;});
    globalThis.fetch=async(url)=>{
      fetchCalls.push(String(url));
      return new Response(JSON.stringify({query:'testimony',mode:'hybrid',release_id:relId,total:0,hasMore:false,tookMs:5,results:[]}),{status:200});
    };
    const fakeClient={
      async request(kind){
        if(kind==='info')return infoPromise;
        return {total:0,rows:[],next:null};
      },
      async accountability(){
        return {releaseId:relId,availability:{retiredLinks:'ready',removedOn:'ready',recoveries:'ready'},counts:{removedOn:0,hidden:0,retiredRedirected:0,retiredRemoved:0,recoveredOnly:0,withIdentityNote:0,multiEdition:0},total:0,rows:[]};
      },
      async listEntities(kind,args){
        listEntitiesCalls.push({kind,args});
        return {total:1,rows:[{subject_key:'119-hr-475',bill_id:'119-hr-475',congress:119,title:'Demo Accountability Bill'}],next:null};
      },
    };

    function Harness({initialNav}){
      const [nav,setNav]=React.useState(initialNav);
      return React.createElement(Workspace,{
        client:fakeClient,
        nav,
        navigate:change=>setNav(prev=>({...prev,...change})),
        rawBase:'https://congressional-data.spicygov.ai/',
      });
    }

    const container=dom.window.document.getElementById('root');
    const root=createRoot(container);

    // 1. A deep link starts one passage search independently of archive metadata.
    await act(async()=>{
      root.render(React.createElement(Harness,{
        initialNav:readArchiveNavigation('?tab=documents&mode=passages&q=testimony&congress=119&chamber=house&committee=hsif00'),
      }));
    });
    assert.equal(fetchCalls.length,1,'Must POST /v1/search once while info is pending');
    assert.match(fetchCalls[0],/\/v1\/search$/);
    // Verify unsupported activeFilters pills are hidden in passages mode while Search pill stays visible
    const passageFilterPills=[...container.querySelectorAll('.archive-active-filters .archive-filter-pill')].map(el=>el.textContent?.trim());
    assert(passageFilterPills.some(t=>t?.startsWith('Search:')), 'Search pill stays visible');
    assert(!passageFilterPills.some(t=>t?.includes('Chamber:')), 'Chamber pill hidden in passages mode');
    assert(!passageFilterPills.some(t=>t?.includes('119th Congress')), 'Congress pill hidden in passages mode');

    await act(async()=>{
      resolveInfo({
        releaseId:relId,
        count:10,
        facets:[],
        committees:[],
        kindSynonyms:[],
        entityCounts:{meetings:1,committees:1,witnesses:1,organizations:1,members:1,bills:1,nominations:0},
      });
    });
    assert.equal(fetchCalls.length,1,'Resolving archive info must not repeat the passage search');

    // 2. Switch to Archive changes, then click Bills & Nominations (subjects) -> must call listEntities('subjects')
    const accBtn=[...container.querySelectorAll('.explorer-tabs button')].find(b=>b.textContent?.includes('Archive changes'));
    assert(accBtn,'Accountability tab button should render');
    await act(async()=>{accBtn.click();});
    assert.equal(listEntitiesCalls.length,0);
    const accFilterPills=[...container.querySelectorAll('.archive-active-filters .archive-filter-pill')].map(el=>el.textContent?.trim());
    assert(!accFilterPills.some(t=>t?.includes('Chamber:')), 'Chamber pill hidden in accountability mode');

    const subjBtn=[...container.querySelectorAll('.explorer-tabs button')].find(b=>b.textContent?.includes('Bills & Nominations'));
    assert(subjBtn,'Bills & Nominations tab button should render');
    await act(async()=>{subjBtn.click();});
    assert.equal(listEntitiesCalls.length,1,'Switching from accountability to subjects must trigger listEntities');
    assert.equal(listEntitiesCalls[0].kind,'subjects');
    assert(container.textContent?.includes('Demo Accountability Bill'),'Bills & Nominations results must render instead of error notice');
    assert(!container.textContent?.includes('Could not load bills and nominations'));

    // A failed direct route offers retry. A completed empty lookup shows the missing-record notice.
    for(const field of ['person','witness']){
      let reads=0;
      fakeClient[field==='person'?'getPerson':'getWitness']=async()=>{
        if(++reads===1)throw new Error('Archive file unavailable');
        return null;
      };
      await act(async()=>{
        root.render(React.createElement(Harness,{key:field,initialNav:readArchiveNavigation('?tab=witnesses&'+field+'=key')}));
      });
      const alert=container.querySelector('[role="alert"]');
      assert.match(alert?.textContent??'',/Archive file unavailable/);
      assert(!container.textContent.includes('No matching witness found.'));
      await act(async()=>{alert.querySelector('button').click();});
      assert.equal(reads,2);
      assert(container.textContent.includes('No matching witness found.'));
    }
    // A stale secondary witness key must not hide the selected person profile.
    let staleReads = 0;
    fakeClient.getWitness = async () => {staleReads++;throw new Error('Stale witness unavailable');};
    fakeClient.getPerson = async () => ({person_key:'current',name:'Current person',appearances:[],documents:[]});
    await act(async()=>{
      root.render(React.createElement(Harness,{key:'mixed',initialNav:readArchiveNavigation('?tab=witnesses&person=current&witness=stale')}));
    });
    assert(container.querySelector('[data-archive-entity="person"]'));
    assert.equal(staleReads,0);

    await act(async()=>{root.unmount();});
  }finally{
    globalThis.window=prevWindow;
    globalThis.document=prevDocument;
    globalThis.fetch=prevFetch;
    globalThis.IS_REACT_ACT_ENVIRONMENT=prevActEnv;
  }
});

const {DisclosureDetails}=await compile('WitnessProfilesSections.tsx');
test('DisclosureDetails renders House Rule XI grant disclosures and career background sections cleanly and omits them when absent',()=>{
  const tntDoc={
    ...row,
    list_row:42,
    filename:'Witness-Truth-in-Testimony-Form.pdf',
    title:'Truth in Testimony Disclosure Form',
    document_kind:['witness-truth-in-testimony'],
    saved_body_sha256:'88'.repeat(32),
  };
  const html=renderToStaticMarkup(React.createElement(DisclosureDetails,{
    onSelect:()=>{},
    profile:{
      sources:{['88'.repeat(32)]:{...tntDoc,link_key:'42'.repeat(8)}},
      available:true,
      releaseId:'c118-plus-3ba-test',
      publishedAt:'2026-12-08T22:52:15Z',
      witnessKeys:['00be09eb149a8f02'],
      grants:[
        {
          claim_id:'wgd_fed_1',
          witness_key:'00be09eb149a8f02',
          body_sha:'88'.repeat(32),
          disclosure_type:'federal_grant_contract',
          funding_source:'Department of Commerce',
          normalized_funding_source:'Department of Commerce',
          recipient_entity:'SentinelOne',
          foreign_entity:null,
          grant_or_contract_type:'contract',
          amount_raw:'$11,242,139',
          amount_usd:11242139,
          fiscal_years:'FY2023-FY2025',
          signature_date_iso:'2025-01-22',
          evidence_quote:'Department of Commerce $11,242,139',
          byte_start:4210,
          byte_end:4244,
          on_ocr_page:false,
          ocr_repaired:false,
          attachment_status:'accepted_at_appearance',
        },
        {
          claim_id:'wgd_for_1',
          witness_key:'00be09eb149a8f02',
          body_sha:'88'.repeat(32),
          disclosure_type:'foreign_gov_payment',
          funding_source:'European Space Agency',
          normalized_funding_source:'European Space Agency',
          recipient_entity:'SentinelOne',
          foreign_entity:'European Space Agency',
          grant_or_contract_type:'contract',
          amount_raw:'$1.59M',
          amount_usd:1590000,
          fiscal_years:'awarded in 2022',
          signature_date_iso:null,
          evidence_quote:'Payload delivery contract with European Space Agency: $1.59M',
          byte_start:5494,
          byte_end:5729,
          on_ocr_page:true,
          ocr_repaired:false,
          attachment_status:'accepted_at_appearance',
        },
      ],
      careerClaims:[
        {
          claim_id:'wcc_emp_1',
          witness_key:'00be09eb149a8f02',
          body_sha:'88'.repeat(32),
          claim_type:'employment',
          organization:'SentinelOne',
          normalized_organization:'SentinelOne',
          parent_body:null,
          normalized_parent_body:null,
          role:'Vice President for Cybersecurity Strategy',
          degree_level:null,
          field_of_study:null,
          start_year:2020,
          end_year:2025,
          date_scope:'role_exact',
          as_of_date:'2025-01-22',
          evidence_quote:'Position/Title: Vice President for Cybersecurity Strategy, SentinelOne',
          byte_start:5047,
          byte_end:5117,
          on_ocr_page:false,
          ocr_repaired:false,
          attachment_status:'accepted_at_appearance',
        },
        {
          claim_id:'wcc_fid_1',
          witness_key:'00be09eb149a8f02',
          body_sha:'88'.repeat(32),
          claim_type:'fiduciary',
          organization:'Scientific Advisory Committee',
          normalized_organization:'Scientific Advisory Committee',
          parent_body:'Face the Fight',
          normalized_parent_body:'Face the Fight',
          role:'Co-Chair',
          degree_level:null,
          field_of_study:null,
          start_year:2023,
          end_year:null,
          date_scope:'role_exact',
          as_of_date:'2025-01-22',
          evidence_quote:'2023-Pres. Face the Fight, Scientific Advisory Committee Co-Chair',
          byte_start:1319,
          byte_end:1384,
          on_ocr_page:false,
          ocr_repaired:false,
          attachment_status:'accepted_at_appearance',
        },
      ],
    },
  }));
  for(const text of [
    'Federal Grants &amp; Foreign Funding Disclosures (House Rule XI)',
    'Federal Grant/Contract',
    'Foreign Gov Payment',
    'Department of Commerce',
    '$11,242,139',
    'Recipient: SentinelOne',
    'Fiscal years: FY2023-FY2025',
    'Signed: 2025-01-22',
    'European Space Agency',
    '$1,590,000',
    'Payload delivery contract with European Space Agency: $1.59M',
    'Open source: Truth in Testimony Disclosure Form',
    'Career &amp; Fiduciary Background',
    'Employment',
    'Fiduciary',
    'Face the Fight — Scientific Advisory Committee',
    'Co-Chair',
    '2020–2025',
    'From 2023 (reported 2025-01-22)',
  ])assert(html.includes(text),`Missing in WitnessDetail profiles output: ${text}`);

  const emptyHtml=renderToStaticMarkup(React.createElement(WitnessDetail,{
    witness:{witness_key:'00be09eb149a8f02',name:'Morgan Reed',appearances:[],documents:[]},
    witnessProfile:{available:false,releaseId:null,publishedAt:null,witnessKeys:['00be09eb149a8f02'],grants:[],careerClaims:[]},
  }));
  assert(!emptyHtml.includes('Federal Grants'));
  assert(!emptyHtml.includes('Career &amp; Fiduciary Background'));

  // P2-4: never heuristically link an unrelated PDF when body_sha does not match.
  const unmatchedDoc={
    ...row,
    list_row:99,
    filename:'Other-Hearing-Truth-in-Testimony-Biography.pdf',
    title:'Unrelated Hearing Biography',
    document_kind:['witness-truth-in-testimony','witness-biography'],
    saved_body_sha256:'99'.repeat(32),
  };
  const unmatchedHtml=renderToStaticMarkup(React.createElement(WitnessDetail,{
    witness:{
      witness_key:'00be09eb149a8f02',
      name:'Morgan Reed',
      appearances:[{event_id:118777,witness_key:'00be09eb149a8f02',title:'Hearing',page_url:'https://committee.house.gov/hearing/118777'}],
      documents:[unmatchedDoc],
    },
    onSelect:()=>{},
    witnessProfile:{
      available:true,
      releaseId:'c118-plus-3ba-test',
      publishedAt:'2026-12-08T22:52:15Z',
      witnessKeys:['00be09eb149a8f02'],
      grants:[{
        claim_id:'wgd_unmatched',
        witness_key:'00be09eb149a8f02',
        body_sha:'77'.repeat(32),
        disclosure_type:'federal_grant_contract',
        funding_source:'NSF',
        normalized_funding_source:'NSF',
        recipient_entity:null,
        foreign_entity:null,
        grant_or_contract_type:'grant',
        amount_raw:'$10,000',
        amount_usd:10000,
        fiscal_years:null,
        signature_date_iso:null,
        evidence_quote:'NSF $10,000',
        byte_start:1,
        byte_end:12,
        on_ocr_page:false,
        ocr_repaired:false,
        attachment_status:'accepted_at_appearance',
      }],
      careerClaims:[],
    },
  }));
  assert(!unmatchedHtml.includes('Open source:'));
  assert(!unmatchedHtml.includes('NSF')&&!unmatchedHtml.includes('777777777777'));
  assert(!unmatchedHtml.includes('Show funding disclosures'));
});

test('J1-1 and J0-3: WitnessDetail and OrganizationDetail render SpicyEntities standing relationships and clickable canonical org badges',()=>{
  const witnessHtml=renderToStaticMarkup(React.createElement(WitnessDetail,{
    witness:{
      witness_key:'00be09eb149a8f02',
      name:'Morgan Reed',
      organizations:['Department of Energy'],
      positions:['Deputy Secretary'],
      appearances:[{event_id:118777,witness_key:'00be09eb149a8f02',title:'Energy Grid Hearing',meeting_date:'2025-01-22'}],
      documents:[],
      preparedIdentity:{attribution:'verified',
      resolved:true,
      asOf:'2026-12-09',
      relationshipsAvailable:true,
      relationshipsReleaseId:'urn:spicyentities:release:seed-v41:test',
      witnessDecisions:[],
      entities:[{
        entity_id:'person:1111111111111111',
        entity_kind:'person',
        canonical_name:'Morgan Reed',
        kind_detail:'hearing_witness',
        status:'active',
        resolution_status:'current',
        current_entity_id:'person:1111111111111111',
        current_successor_entity_ids:[],
        identifier_count:1,
        identifiers:[],
        spicyGovLinks:[],
        relationshipsSummary:{total:2,outgoingCount:2,incomingCount:0,byType:{testified_representing:1,former_official_of:1}},
        relationships:[
          {
            relationship_key:'k1',
            relationship_type:'testified_representing',
            direction:'outgoing',
            subject_entity_id:'person:1111111111111111',
            subject_kind:'person',
            subject_system:'ct_witness_appearance',
            subject_identifier:'00be09eb149a8f02',
            object_entity_id:'org:0f82a504e59893b4',
            object_kind:'organization',
            object_system:'federal_agencies',
            object_identifier:'energy-department',
            counterparty_entity_id:'org:0f82a504e59893b4',
            counterparty_kind:'organization',
            counterparty_name:'Energy Department',
            counterparty_kind_detail:'federal_agency',
            role_detail:'Deputy Secretary',
            valid_from:'2025-01-22',
            valid_through:'2025-01-22',
            is_current:false,
            assumed_open:false,
            asserted_by:'congressional-tech:witness-appearances',
            episode_count:2,
            conflict:false,
          },
          {
            relationship_key:'k2',
            relationship_type:'former_official_of',
            direction:'outgoing',
            subject_entity_id:'person:1111111111111111',
            subject_kind:'person',
            subject_system:'lda_lobbyist',
            subject_identifier:'999',
            object_entity_id:'org:fbcb63e2b6a3ce11',
            object_kind:'organization',
            object_system:'federal_agencies',
            object_identifier:'defense-department',
            counterparty_entity_id:'org:fbcb63e2b6a3ce11',
            counterparty_kind:'organization',
            counterparty_name:'Defense Department',
            counterparty_kind_detail:'federal_agency',
            role_detail:'Assistant Secretary',
            valid_from:'2018-01-01',
            valid_through:'2021-01-20',
            is_current:false,
            assumed_open:false,
            asserted_by:'lda:covered-positions',
            episode_count:1,
            conflict:false,
          },
        ],
      }],
    },
  }})) + renderToStaticMarkup(React.createElement(DisclosureDetails,{
    profile:{
      organizationBadges:Object.fromEntries(['org:d96dad9ec8acc521','org:0f82a504e59893b4'].map(entity_id=>
        [entity_id,{available:true,entity:{entity_id,canonical_name:'Organization',identifiers:[]}}])),
      available:true,
      releaseId:'j03-test',
      publishedAt:'2026-12-09T15:00:00Z',
      witnessKeys:['00be09eb149a8f02'],
      grants:[{
        claim_id:'wgd_j03',
        witness_key:'00be09eb149a8f02',
        body_sha:'88'.repeat(32),
        disclosure_type:'federal_grant_contract',
        funding_source:'NSF',
        normalized_funding_source:'NSF',
        recipient_entity:'Georgetown University',
        foreign_entity:null,
        grant_or_contract_type:'grant',
        amount_raw:'$250,000',
        amount_usd:250000,
        fiscal_years:'FY2024',
        signature_date_iso:'2025-01-22',
        evidence_quote:'NSF $250,000 to Georgetown University',
        byte_start:1,
        byte_end:40,
        on_ocr_page:false,
        ocr_repaired:false,
        attachment_status:'accepted_at_appearance',
        spicyentities_org_id:'org:d96dad9ec8acc521',
        spicyentities_org_match_tier:'authoritative_unique_exact',
      }],
      careerClaims:[{
        claim_id:'wcc_j03',
        witness_key:'00be09eb149a8f02',
        body_sha:'88'.repeat(32),
        claim_type:'employment',
        organization:'Department of Energy',
        normalized_organization:'Department of Energy',
        parent_body:null,
        normalized_parent_body:null,
        role:'Deputy Secretary',
        degree_level:null,
        field_of_study:null,
        start_year:2021,
        end_year:2024,
        date_scope:'role_exact',
        as_of_date:'2025-01-22',
        evidence_quote:'Deputy Secretary at Department of Energy (2021-2024)',
        byte_start:1,
        byte_end:51,
        on_ocr_page:false,
        ocr_repaired:false,
        attachment_status:'accepted_at_appearance',
        spicyentities_org_id:'org:0f82a504e59893b4',
        spicyentities_org_match_tier:'federal_agency_exact',
      }],
    },
  }));
  for(const text of [
    'data-spicyentities-relationships="true"',
    'Organizations represented in testimony (1)',
    'Energy Department',
    '2 appearances',
    'Related people and organizations (1)',
    'Former Official Of',
    'Defense Department',
    '2018–2021',
    'data-spicyentities-org-id="org:d96dad9ec8acc521"',
    'data-spicyentities-org-id="org:0f82a504e59893b4"',
    'Organization sources',
  ])assert(witnessHtml.includes(text),`Missing in WitnessDetail J1-1/J0-3 output: ${text}`);

  const orgHtml=renderToStaticMarkup(React.createElement(OrganizationDetail,{
    organization:{
      org_id:'ct_org_energy',
      display_name:'Department of Energy',
      kind:'federal_agency',
      organization_ids:[{scheme:'wikidata',value:'Q217810'}],
      appearances:[],
      documents:[],
      preparedIdentity:{attribution:'registry',
      resolved:true,
      asOf:'2026-12-09',
      relationshipsAvailable:true,
      relationshipsReleaseId:'urn:spicyentities:release:seed-v41:test',
      witnessDecisions:[],
      entities:[{
        entity_id:'org:0f82a504e59893b4',
        entity_kind:'organization',
        canonical_name:'Energy Department',
        kind_detail:'federal_agency',
        status:'active',
        resolution_status:'current',
        current_entity_id:'org:0f82a504e59893b4',
        current_successor_entity_ids:[],
        identifier_count:2,
        identifiers:[],
        spicyGovLinks:[],
        relationshipsSummary:{total:2,outgoingCount:0,incomingCount:2,byType:{testified_representing:1,ultimate_parent:1}},
        relationships:[
          {
            relationship_key:'org_k1',
            relationship_type:'testified_representing',
            direction:'incoming',
            subject_entity_id:'person:1111111111111111',
            subject_kind:'person',
            subject_system:'ct_witness_appearance',
            subject_identifier:'00be09eb149a8f02',
            object_entity_id:'org:0f82a504e59893b4',
            object_kind:'organization',
            object_system:'federal_agencies',
            object_identifier:'energy-department',
            counterparty_entity_id:'person:1111111111111111',
            counterparty_kind:'person',
            counterparty_name:'Morgan Reed',
            counterparty_kind_detail:'hearing_witness',
            role_detail:'Deputy Secretary',
            valid_from:'2025-01-22',
            valid_through:'2025-01-22',
            is_current:false,
            assumed_open:false,
            asserted_by:'congressional-tech:witness-appearances',
            episode_count:1,
            conflict:false,
          },
          {
            relationship_key:'org_k2',
            relationship_type:'ultimate_parent',
            direction:'incoming',
            subject_entity_id:'org:4444444444444444',
            subject_kind:'organization',
            subject_system:'sam',
            subject_identifier:'SUB001',
            object_entity_id:'org:0f82a504e59893b4',
            object_kind:'organization',
            object_system:'federal_agencies',
            object_identifier:'energy-department',
            counterparty_entity_id:'org:4444444444444444',
            counterparty_kind:'organization',
            counterparty_name:'Grid Modernization Lab',
            counterparty_kind_detail:'sam_registrant',
            role_detail:null,
            valid_from:'2022-01-01',
            valid_through:null,
            is_current:true,
            assumed_open:true,
            asserted_by:'usaspending:prime-transaction-parent',
            episode_count:1,
            conflict:false,
          },
        ],
      }],
    },
  },onWitness:()=>{}}));
  for(const text of [
    'Witnesses who represented this organization (1)',
    'Morgan Reed',
    'Related people and organizations (1)',
    'Subsidiary',
    'Grid Modernization Lab',
  ])assert(orgHtml.includes(text),`Missing in OrganizationDetail J1-1 output: ${text}`);
});

test('member assignments keep dated archive roles and independent registry history under each exact code', () => {
  const history = (committeeCode,entityId,name) => ({committeeCode,entityId,name,relationshipKey:'assignment/'+entityId,
    source:'congress:committee-assignments',role:'rank 7',from:'2013-01-03',through:'2025-01-02',episodes:6});
  const member = {name:'Roster fixture',roster_entries:[
    {committee_key:'HSIF00',name:'Energy Committee',congress:113,role:'Chair',source_granule:'CDIR-2014'},
    {committee_key:'hsif00',name:'Energy Committee',congress:116,role:'Ranking Member',rank:2},
    ...['1','2','3','4'].map(n => ({committee_key:'hsif0'+n,name:'Subcommittee '+n,congress:116})),
  ],preparedIdentity:{memberAssignments:[
    history('hsif00','org:1','Energy Committee'),history('hszz00','org:2','Energy Committee'),
    history(null,'org:without-code',null),
  ]}};
  for (const compact of [true,false]) {
    const html = renderToStaticMarkup(React.createElement(MemberDetail,{member,compact,onCommittee:()=>{}}));
    assert.equal((html.match(/data-member-committee="hsif00"/g) ?? []).length,1);
    assert.equal((html.match(/data-member-registry-assignment=/g) ?? []).length,3);
    assert.equal((html.match(/data-member-roster-congress="113"/g) ?? []).length,1);
    for (const label of ['116th Congress','113th Congress','Ranking Member','Rank 2','Chair','CDIR-2014',
      '2013-01-03','2025-01-02','6 episodes','congress:committee-assignments','org:without-code']) assert.ok(html.includes(label),label);
    assert.ok(!html.includes('114th Congress'));
    assert.ok(html.includes('data-member-committee="hszz00"'));
    assert.equal(html.includes('data-member-more-committees'),compact);
  }
  const registryOnly=renderToStaticMarkup(React.createElement(MemberDetail,{member:{name:'Registry-only member',preparedIdentity:member.preparedIdentity}}));
  assert.ok(registryOnly.includes('Committee Assignments (3)') && registryOnly.includes('Registry history'));
});

test('profile sources keep a single biography, deduplicate record links and omit internal-only keys', async () => {
  const {ProfileSources} = await compile('ProfileSources.tsx');
  const native = [{scheme:'bioguide',value:'P000034'}, {scheme:'bag',value:'internal-key'}];
  const {parseEmbeddedIdentifiersTsv, resolvedIdentity, summarizeStandingRelationships} =
    await import('../src/components/explorer/archive/spicyentities-lookup.ts');
  const {hasSpicyGovCandidate,hasSpicyGovAgency} = await import('./spicygov-identifiers.mjs');
  const coverage = {fec_candidate:hasSpicyGovCandidate,regulations_gov_agency:hasSpicyGovAgency};
  const agencies = resolvedIdentity({canonical_name:'Agencies'},parseEmbeddedIdentifiersTsv('agency_code\tEPA\nagency_code\tNNCO'),
    [],summarizeStandingRelationships([]),coverage);
  assert.deepEqual(agencies.spicyGovLinks.map(link=>link.value),['EPA']);
  const ids = parseEmbeddedIdentifiersTsv([
    ...Array.from({length:40}, (_,i) => 'ct_witness_appearance\t'+i+'\t1'),
    'bioguide_id\tP000034', 'fec_candidate\tH8NJ03073', 'fec_candidate\tS6NJ00263',
  ].join('\n'));
  const entities = [resolvedIdentity({canonical_name:'Frank Pallone'},ids,[],summarizeStandingRelationships([]),coverage)];
  const missing = resolvedIdentity({canonical_name:'Fred Keller'},parseEmbeddedIdentifiersTsv('fec_candidate\tH9PA12018'),
    [],summarizeStandingRelationships([]),coverage);
  const single = renderToStaticMarkup(React.createElement(ProfileSources,{entities:[missing]}));
  assert.match(single,/www\.fec\.gov\/data\/candidate\/H9PA12018/);
  assert(!single.includes('https://spicygov.ai/'));
  // A previously published profile can still carry a retired URL.
  entities[0].spicyGovLinks = [{value:'P000034', href:'https://spicygov.ai/?table=members', label:'Old profile'}];
  const html = renderToStaticMarkup(React.createElement(ProfileSources,{identifiers:native,entities}));
  assert(!html.includes('?table='));
  assert.equal((html.match(/bioguide\.congress\.gov/g) ?? []).length,1);
  assert.match(html, /Congressional biography<\/a>.*<summary>Sources<\/summary>.*Bioguide ID.*P000034/s);
  assert.match(html, /www\.fec\.gov\/data\/candidate\/H8NJ03073\/.*Candidate campaign finances/s);
  assert.equal((html.match(/Member profile on SpicyGov/g) ?? []).length, 1);
  assert.match(html, /#\/entity\/member-of-congress\/P000034.*Member profile on SpicyGov/s);
  assert.match(html, /www\.fec\.gov\/data\/candidate\/S6NJ00263\//);
  assert.equal((html.match(/https:\/\/spicygov\.ai\//g) ?? []).length, 1);
  assert(!html.includes('internal-key'));
  assert.equal(renderToStaticMarkup(React.createElement(ProfileSources,{identifiers:[native[1]]})), '');
});

test('testimony groups use canonical parties and distinct hearing identities, retaining the record behind each link', async () => {
  const {TestimonyGroups} = await compile('TestimonyGroups.tsx');
  const source={eventId:'301',witnessKey:'wa',title:'Budget outlook',date:'2005-01-20',
    organizations:[{id:'agency',name:'Budget Office'}]};
  const row={relationship_key:'a',role_detail:'Director',direction:'outgoing',counterparty_name:'Budget Office',
    counterparty_entity_id:'org:a',testimony:source};
  const rows=[row,{...row,relationship_key:'b',role_detail:'director',testimony:{...source,witnessKey:'wb'}},
    {...row,relationship_key:'c',testimony:{...source,eventId:undefined,packageId:'CHRG-xx',documentKey:'document',witnessKey:'wc'}},
    {...row,relationship_key:'d',counterparty_entity_id:'org:other',testimony:undefined}];
  const html=renderToStaticMarkup(React.createElement(TestimonyGroups,{rows,total:5,isOrg:false}));
  for(const text of ['Organizations represented in testimony (2)','Based on 4 of 5 testimony records','View 2 hearings',
    'View 1 record','?tab=organizations&amp;org=agency','?tab=hearings&amp;hearing=301','?tab=documents&amp;key=document',
    '?tab=witnesses&amp;witness=wa','?tab=witnesses&amp;witness=wb'])assert.ok(html.includes(text),text);
  assert.equal((html.match(/hearing=301/g)??[]).length,1);
  const incoming = ['alice','alicia'].map(personKey=>({...row,direction:'incoming',counterparty_entity_id:'person:shared',
    counterparty_name:personKey,testimony:{...source,witnessKey:personKey+'1',personKey}}));
  const reverse=renderToStaticMarkup(React.createElement(TestimonyGroups,{rows:incoming,total:2,isOrg:true}));
  for(const text of ['Witnesses who represented this organization (2)','person=alice','person=alicia'])assert(reverse.includes(text));
  const prints = ['one','two'].map(key=>({...row,relationship_key:key,testimony:{...source,
    eventId:undefined,packageId:'CHRG-'+key,documentKey:key}}));
  const copies=renderToStaticMarkup(React.createElement(TestimonyGroups,{rows:prints,total:2,isOrg:false}));
  assert.equal(copies.split('Budget outlook').length-1,2);
  for(const text of ['View 2 hearings','key=one','key=two'])assert(copies.includes(text));
  const page='https://www.banking.senate.gov/hearings/housing-finance';
  const undated = {...row,valid_from:'1995-01-01',valid_through:'1995-01-01',testimony:{...source,
    title:undefined,date:undefined,eventId:undefined,hearingUrl:page}};
  const sourceHtml=renderToStaticMarkup(React.createElement(TestimonyGroups,{rows:[undated],total:1,isOrg:false}));
  for(const text of [page,'Housing finance','Date unavailable','View 1 hearing'])assert(sourceHtml.includes(text));
  assert(!sourceHtml.includes('1995'));
});

test('member pages use published hearing documents without guessing which unnamed appearance belongs to each',async()=>{
  const {JSDOM}=await import('jsdom');
  const doc={filename:'CHRG-112shrg25115.pdf',document_kind:['published-hearing'],document_date:'2012-11-29',title:'Sandy and its impacts',list_row:1};
  const member={name:'Sample Member',bioguide_id:'M000001',preparedHearings:'verified',hearings:[
    {event_id:null,title:null,name_matched:true},{event_id:null,title:null,name_matched:true},
    {event_id:'45',title:'Member Day',name_matched:true},
  ],documents:[doc,{...doc,filename:'chrg-112shrg25115.pdf',list_row:2},doc,
    {...doc,list_row:3,filename:'statement.pdf',document_kind:['statement'],title:'Written statement'}]};
  const render=member=>JSDOM.fragment(renderToStaticMarkup(React.createElement(MemberDetail,{member,onSelect:()=>{}})));
  const page=render(member);
  assert.equal(page.querySelectorAll('a[href="https://www.govinfo.gov/app/details/CHRG-112shrg25115"]').length,1);
  assert.match(page.textContent,/November 29, 2012/);
  assert.match(page.textContent,/Hearings \(2\)/);
  assert.equal(page.querySelector('a[href*="hearing=45"]').textContent,'Member Day');
  assert.match(page.textContent,/Possible appearance/);
  assert.doesNotMatch(page.textContent,/Published hearings|Hearing listings/);
  assert.match(page.textContent,/Other documents \(1\)/);
  assert.match(page.textContent,/Written statement/);
  assert.equal([...page.querySelectorAll('button')].filter(b=>b.textContent.startsWith('Open archived copy')).length,2);
  assert.doesNotMatch(page.textContent,/name-matched/);
  const joined=render({...member,documents:[{...doc,meeting_keys:['45']}]});
  assert.equal(joined.querySelectorAll('a[href*="hearing=45"]').length,1);
  assert.equal(joined.querySelector('a[href*="hearing=45"]').closest('li').querySelectorAll('a[href*="govinfo.gov"]').length,1);
  assert.doesNotMatch(joined.textContent,/Hearing listings/);
  const empty=render({...member,hearings:[{name_matched:true}],documents:[]});
  assert.equal(empty.querySelectorAll('a[href*="hearing="],a[href*="govinfo.gov"]').length,0);
  assert.doesNotMatch(empty.textContent,/Hearing listings \(/);
});

test('member hearing dates, committee links and document-only events retain their separate meanings',async()=>{
  const {JSDOM}=await import('jsdom');
  const member={name:'Sample Member',bioguide_id:'M000001',preparedHearings:'verified',hearings:[
    {event_id:'45',title:'Member Day',meeting_date:'2019-12-11',committee_keys:['hsag00'],name_matched:true},
    {event_id:'46',title:'Member Day',meeting_date:'2021-05-04',committee_keys:['hsap00']},
  ],document_hearings:[{event_id:'47',title:'Financial services markup',meeting_date:'2015-12-08'}],
    documents:[2187,2205].map((n,i)=>({list_row:i,title:'Amendment',meeting_keys:['47'],document_date:'2015-12-08',
      filename:`BILLS-114-${n}-M000001-Amdt-001a.pdf`,document_kind:['committee-amendment'],measure_keys:[`114-hr-${n}`]}))};
  const page=JSDOM.fragment(renderToStaticMarkup(React.createElement(MemberDetail,{member,onSelect:()=>{}})));
  const hearing=id=>page.querySelector(`a[href*="hearing=${id}"]`).closest('li');
  assert.match(hearing('45').textContent,/December 11, 2019/);
  assert(hearing('45').querySelector('a[href*="committee=hsag00"]'));
  assert(hearing('46').querySelector('a[href*="committee=hsap00"]'));
  assert.match(page.textContent,/Hearings \(3\)/);
  assert.match(hearing('47').textContent,/Linked by document only/);
  assert.equal(page.querySelectorAll('a[href*="hearing=47"]').length,1);
  assert.match(hearing('47').textContent,/Financial services markup/);
  assert.deepEqual([...hearing('47').querySelectorAll('button')].map(button=>button.textContent),
    ['Amendment 001a · H.R. 2187','Amendment 001a · H.R. 2205']);
});

test('committee groups separate support documents under their linked hearing, keeping publisher numbering',async()=>{
  const {JSDOM}=await import('jsdom');
  const committee={committee_key:'hsvr00',hearings:[{event_id:'115166',title:'Suicide prevention',meeting_date:'2022-09-29'}],
    documents:[13,1,7].map(n=>({list_row:n,meeting_keys:['115166'],document_date:'2022-09-29',
      filename:`HHRG-117-VR00-20220929-SD${String(n).padStart(3,'0')}.pdf`,document_kind:['meeting-support']}))};
  const page=JSDOM.fragment(renderToStaticMarkup(React.createElement(CommitteeDetail,{committee,onSelect:()=>{}})));
  const group=page.querySelector('li.archive-hearing-card');
  assert.equal(group.querySelector('a[href*="hearing=115166"]').textContent,'Suicide prevention');
  assert.deepEqual([...group.querySelectorAll('button')].map(button=>button.textContent),
    ['Meeting Support Document 13','Meeting Support Document 1','Meeting Support Document 7']);
});

test('archive changes identify a download with its linked edition and size while details preserve the filename',async()=>{
  const {JSDOM}=await import('jsdom');
  const {AccountabilityView}=await compile('AccountabilityView.tsx');
  const document={...row,title:null,filename:'Download.aspx',format:'zip',version_keys:['publication']};
  const data={counts:{multiEdition:1},total:1,rows:[{churn_kind:'multi_edition',list_row:0,edition_count:1,
    document:{...document,saved_bytes:823296,edition_title:'Publisher report | Committee Repository | U.S. House of Representatives'}}]};
  const page=JSDOM.fragment(renderToStaticMarkup(React.createElement(AccountabilityView,{data,kindFilter:'multi_edition',offset:0,pageSize:30})));
  assert.equal(page.querySelector('.archive-document strong').textContent,'Publisher report');
  assert.equal(page.querySelector('.archive-row-format').textContent,'ZIP');
  assert.match(page.querySelector('.archive-row-dates').textContent,/804 KB/);
  assert.doesNotMatch(page.textContent,/Download.aspx/);
  const detailPage=JSDOM.fragment(renderToStaticMarkup(React.createElement(ArchiveDetail,{
    entry:{document,detail,sources:[],recoveries:[]},versions:[{...row,list_row:3,version_keys:['publication']}],
    rawBase:'https://raw.test/',onSelect:()=>{},onOpenSaved:()=>{},
  })));
  assert.equal(detailPage.querySelector('h2').textContent,'Publisher report');
  assert.match(detailPage.textContent,/Title from linked edition/);
  assert.match(detailPage.textContent,/Original filenameDownload.aspx/);
});

test('document cards lead to a person and the related records without repeating listings',()=>{
  const card={...row,meeting_keys:['118001'],committee_keys:['hsju00'],measure_keys:['118-hr-475'],
    witness_keys:['listing-1'],witnessLink:{label:'Jamie Example',person:'person-1'}};
  const html=renderToStaticMarkup(React.createElement(ArchiveRows,{rows:[card],onSelect:()=>{}}));
  for(const target of ['witnesses&amp;person=person-1','hearings&amp;hearing=118001','committees&amp;committee=hsju00','subjects&amp;subject=118-hr-475']){
    assert.equal(html.split('href="?tab='+target+'"').length,2,html);
  }
  assert.equal(html.split('Jamie Example').length,2);
  assert(!html.includes('listing-1'));
});

test('a repeated statement URL appears once and keeps its evidence',async()=>{
  const {StatementDocuments}=await compile('ArchiveRows.tsx');
  const url='https://publisher.test/statement.pdf';
  const html=renderToStaticMarkup(React.createElement(StatementDocuments,{urls:[url,url],reviews:[{url,status:'corroborated'}]}));
  assert.equal(html.split(url).length,2);
  assert.match(html,/Publisher statement/);
});

test('hearing rosters gate member links without hiding the witness, role or original record',()=>{
  const witness={witness_key:'740d538829a209a8',person_key:'K000395',name:'Sample witness',
    bioguide_id:'KOOO395',matched_bioguide_id:'K000395',match_basis:'name_chamber',
    position:'Chair',documents:[{list_row:1,title:'Original statement'}]};
  const render=rows=>renderToStaticMarkup(React.createElement(HearingDetail,{
    meeting:{event_id:110820,title:'Public hearing',witnesses:rows},onMember:()=>{},onSelect:()=>{},
  }));
  for(const attribution of ['held',undefined,'partial','unmapped']){
    const html=render([{...witness,preparedIdentity:attribution && {attribution}}]);
    assert.doesNotMatch(html,/member=K000395|Possible member match|View member profile/);
    assert.match(html,/Sample witness/);
    assert.match(html,/Chair/);
    assert.match(html,/Original statement/);
    assert.match(html,/person=K000395/);
  }
  const verified={...witness,bioguide_id:null,preparedIdentity:{attribution:'verified'}};
  assert.match(render([verified]),/member=K000395/);
  assert.match(render([verified]),/Possible member match/);
  assert.match(render([{...verified,match_basis:'publisher_id'}]),/View member profile/);
});

test('unqualified member pages keep independent publications and hide reverse appearance claims',()=>{
  const member={name:'Sample member',bioguide_id:'K000395',hearings:[
    {event_id:110820,name_matched:true,title:'Held attribution'}],
    documents:[{filename:'CHRG-112shrg25115.pdf',document_kind:['published-hearing'],list_row:1}]};
  const html=renderToStaticMarkup(React.createElement(MemberDetail,{member,onSelect:()=>{}}));
  assert.doesNotMatch(html,/Held attribution|hearing=110820|Possible appearance/);
  assert.match(html,/Read published record/);
});

test('prepared hearing actions use the exact event and give one link per player and publication',async()=>{
  const {hearingMaterials}=await import('./hearing-materials.mjs');
  const {JSDOM}=await import('jsdom');
  const index=hearingMaterials();
  const pkg='CHRG-118hhrg12345';
  const print={list_row:0,filename:pkg+'.pdf',document_kind:['published-hearing'],meeting_keys:['42']};
  const statement={list_row:1,document_kind:['witness-statement'],meeting_keys:['42']};
  index.index({event_id:42,videos:[{url:'https://youtu.be/DvtXkDWxjrQ'},{url:'https://www.youtube.com/watch?v=DvtXkDWxjrQ'}],
    transcripts:[{package_id:pkg,list_row:0}],documents:[print,statement],witnesses:[{documents:[statement,print]}]});
  const record={hearings:[{event_id:'42',title:'Budget'},{event_id:'43',title:'Budget'}],documents:[print,statement]};
  index.attach(record);
  assert.equal(record.hearings[0].materials.files,1);
  assert.equal(record.hearings[1].materials,undefined);
  const page=JSDOM.fragment(renderToStaticMarkup(React.createElement(MemberDetail,{
    member:{...record,name:'Sample member',bioguide_id:'A000001',preparedHearings:'verified'},onSelect:()=>{},
  })));
  const card=page.querySelector('[data-hearing-card="event:42"]');
  assert.equal(card.querySelectorAll('a[href*="DvtXkDWxjrQ"]').length,1);
  assert.equal(card.querySelectorAll('a[href*="govinfo.gov"]').length,1);
  assert.equal(card.querySelectorAll('button[aria-label*="archived copy"]').length,1);
  assert.equal(page.querySelectorAll('[data-hearing-materials="43"]').length,0);
});

test('only cohosts of the same joint print on the same day combine materials',async()=>{
  const {hearingMaterials}=await import('./hearing-materials.mjs');
  const index=hearingMaterials();
  const transcripts=[{source:'printed_hearing',package_id:'CHRG-118jhrg51895',list_row:1}];
  const rows=[
    {event_id:1,meeting_date:'2023-04-19',committee_keys:['hsha06'],documents:[{list_row:2}],transcripts},
    {event_id:2,meeting_date:'2023-04-19',committee_keys:['hsgo12'],documents:[{list_row:3}],transcripts},
    {event_id:3,meeting_date:'2023-04-20',transcripts},
    {event_id:4,meeting_date:'2023-04-19',not_held:true,transcripts},
    {event_id:5,meeting_date:'2023-04-19',transcripts:[{...transcripts[0],source:'committee_transcript'}]},
  ];
  for (const row of rows) index.index(row);
  index.finish();
  const appearances=rows.map(({event_id})=>({event_id}));
  index.attach({appearances});
  assert.deepEqual(appearances.map(row=>row.materials.cohosts),[['1','2'],['1','2'],undefined,undefined,undefined]);
  assert.deepEqual(appearances[0].committee_keys,['hsha06','hsgo12']);
  assert.equal(appearances[1].materials.files,2);
});

test('postponed notices link to their source without crediting testimony',()=>{
  const notice=renderToStaticMarkup(React.createElement(WitnessDetail,{witness:{
    witness_key:'notice',name:'Named invitee',witness_type:'postponed_listing',
    page_url:'https://www.banking.senate.gov/hearings/example',appearances:[],
  }}));
  assert.match(notice,/Postponed hearings/);
  assert.match(notice,/href="https:\/\/www.banking.senate.gov\/hearings\/example"/);
  assert.doesNotMatch(notice,/Hearings \(1\)/);
});
