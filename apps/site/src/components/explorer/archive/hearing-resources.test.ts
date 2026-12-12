import assert from 'node:assert/strict';
import {test} from 'node:test';
import {hearingDocuments, hearingMedia, meetingStatusLabel, subjectHeadline} from './hearing-resources.ts';

test('official event pages, players and retained captions remain distinct resources',()=>{
  const url='https://www.senate.gov/isvp/?comm=help&filename=help121026';
  const event='https://www.congress.gov/event/119th-Congress/senate-event/338921';
  const meeting={
    videos:[{url:event,title:'Hearing'},{video_key:'senate:help121026',url,title:'Hearing'}],
    recordings:[{video_key:'senate:help121026',tracks:[{sha256:'first'},{sha256:'second'}]}],
  };
  const {players,eventPages}=hearingMedia(meeting);
  assert.deepEqual(eventPages.map(p=>p.url),[event]);
  assert.deepEqual(players.map(p=>p.url),[url]);
  assert.equal(players[0].label,'Open Senate video player');
  assert.deepEqual(players[0].tracks,meeting.recordings[0].tracks);
  assert.equal(hearingMedia({videos:[{url:event}]}).players.length,0);
  assert.equal(hearingMedia({videos:[{url:'javascript:void()'}]}).players.length,0);
  const byKey=hearingMedia({recordings:[{video_key:'youtube:17qgwxKcRkU'},{video_key:'senate:ag012325'}]});
  assert.deepEqual(byKey.players.map(p=>p.url),['https://www.youtube.com/watch?v=17qgwxKcRkU']);
});

test('distinct recordings sharing the same event title keep unique actions',()=>{
  const media=hearingMedia({videos:['abc','def','abc'].map(id=>({title:'Same',url:'https://www.youtube.com/watch?v='+id}))});
  assert.deepEqual(media.players.map(r=>r.label),['Open on YouTube · 1 of 2','Open on YouTube · 2 of 2']);
});

test('meeting documents link only to unambiguous subjects and preserve unlisted records',()=>{
  const description='Jane Doe, of Montana, to be Commissioner of Agriculture, vice Alan Smith.';
  const subject={nomination_id:'118-pn-200-1',description};
  const reference={description,role:'Nomination',url:null};
  const bill={subject_key:'118-hr-1234'};
  const text={url:'https://www.congress.gov/118/meeting/house/1/documents/BILLS-118hr1234ih.pdf'};
  const prior={...reference,listing_status:'no_longer_listed'};
  const file={url:'https://example.org/hearing%20notice.pdf'};
  const result=hearingDocuments([text,reference,prior,file],[subject,bill],[{filename:'hearing notice.pdf'}]);
  assert.deepEqual(result.citations.get(subject.nomination_id),[reference]);
  assert.deepEqual(result.citations.get(bill.subject_key),[text]);
  assert.deepEqual(result.remaining,[prior]);
  assert.deepEqual(result.originals,[file]);
  const ambiguous=hearingDocuments([reference,text],[subject,{...subject,nomination_id:'118-pn-200-2'}],[]);
  assert.deepEqual(ambiguous.remaining,[text]);
  assert.deepEqual(ambiguous.unmatchedNominations,[reference]);
  assert.equal(subjectHeadline(subject),'Jane Doe · Commissioner of Agriculture');
  assert.equal(subjectHeadline({...subject,description:'Three appointments'}),'Three appointments');
});

test('publisher schedules are not evidence that a meeting was held',()=>{
  assert.equal(meetingStatusLabel({outcome:'unknown',status:'Scheduled'}),'Publisher notice · Scheduled');
  assert.equal(meetingStatusLabel({outcome:'held',status:'Scheduled'}),'Held');
  assert.equal(meetingStatusLabel({outcome:'held',status:'Canceled'}),'Held despite a conflicting notice');
  assert.equal(meetingStatusLabel({outcome:'unknown'}),'');
});
