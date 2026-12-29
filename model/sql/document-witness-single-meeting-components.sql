WITH sources AS (
 SELECT component,meeting_keys FROM document_metadata
 UNION ALL
 SELECT r.component,a.meeting_keys
 FROM saved_recoveries r
 JOIN effective_filenames n ON n.input_id='recovery:'||r.id
 JOIN source_files f ON f.body_sha IS NULL AND f.source_url=r.original_url AND f.filename=n.filename
 JOIN source_annotations a ON f.source_id=a.source_id
), meetings AS (
 -- Keep each single-hearing source for established filename matches. A new
 -- spelling needs agreement across the saved copies and their recoveries.
 SELECT component,max(array_length(meeting_keys)) AS most_keys,
  array_distinct(array_agg(meeting_keys[1]) FILTER (WHERE array_length(meeting_keys)=1)) AS ids
 FROM sources WHERE array_length(meeting_keys)>0
 GROUP BY component
), events AS (
 -- Count malformed keys against agreement before discarding unusable IDs.
 SELECT component,try_cast(unnest(ids) AS BIGINT) AS event_id,
  most_keys=1 AND array_length(ids)=1 AS single_meeting
 FROM meetings
)
SELECT component,event_id,single_meeting FROM events WHERE event_id IS NOT NULL
