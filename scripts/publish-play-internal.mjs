import { createHash, createSign } from 'node:crypto';
import { readFile } from 'node:fs/promises';

const pkg = 'com.revisitedlabs.logisim';
const internalTrackIds = new Set(['qa','internal']);
const expected = 1096;
const hash = '66c651b971dd73d78aa96640efa7f2795c89fa026829b74051907088eb72d074';
const root = 'https://androidpublisher.googleapis.com/androidpublisher/v3/applications/' + pkg;
const mediaRoot = 'https://androidpublisher.googleapis.com/upload/androidpublisher/v3/applications/' + pkg;
const prefix = 'RELEASE_LIFECYCLE_STATE_';
const hasCode = (release) => (release.versionCodes ?? []).some(code => Number(code) === expected);
const summarize = (trackData) => (trackData?.releases ?? []).map(r => ({status:r.status, versions:r.versionCodes ?? []}));

async function authenticate() {
  let credential;
  try { credential = JSON.parse(process.env.GOOGLE_PLAY_SERVICE_ACCOUNT_JSON ?? ''); }
  catch { throw new Error('Missing or invalid GOOGLE_PLAY_SERVICE_ACCOUNT_JSON secret.'); }
  if (credential.type !== 'service_account' || !credential.client_email || !credential.private_key) {
    throw new Error('Google Play secret must be a service-account JSON key.');
  }
  const now = Math.floor(Date.now()/1000);
  const b64 = data => Buffer.from(JSON.stringify(data)).toString('base64url');
  const unsigned = b64({alg:'RS256',typ:'JWT'}) + '.' + b64({
    iss:credential.client_email, scope:'https://www.googleapis.com/auth/androidpublisher',
    aud:'https://oauth2.googleapis.com/token', iat:now, exp:now+3600
  });
  let signature;
  try { signature = createSign('RSA-SHA256').update(unsigned).sign(credential.private_key).toString('base64url'); }
  catch { throw new Error('Google service-account private key could not be used.'); }
  const response = await fetch('https://oauth2.googleapis.com/token', {
    method:'POST', redirect:'error', signal:AbortSignal.timeout(30000),
    body:new URLSearchParams({grant_type:'urn:ietf:params:oauth:grant-type:jwt-bearer',assertion:unsigned+'.'+signature})
  });
  const data = await response.json();
  if (!response.ok || !data.access_token) throw new Error('Google OAuth request failed (HTTP '+response.status+'). Check service-account key and API configuration.');
  console.log('Google OAuth authentication succeeded.');
  return data.access_token;
}

function safeError(data, token) {
  // The raw response must never be printed in a public workflow log.
  const raw = String(data?.error?.message ?? '');
  return raw.replaceAll(token,'[redacted]')
    .replace(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g,'[email]')
    .replace(/[A-Za-z0-9_-]{40,}/g,'[redacted]')
    .replace(/[\r\n]/g,' ').slice(0,300);
}
async function main() {
  const aab = await readFile(process.env.AAB_FILE);
  if (createHash('sha256').update(aab).digest('hex') !== hash) throw new Error('Artifact checksum mismatch; refusing to deploy.');
  console.log('Candidate AAB SHA-256 verified.');
  const token = await authenticate();
  async function call(label, url, method='GET', body=undefined, type='application/json') {
    let response;
    try {
      response = await fetch(url,{method,redirect:'error',signal:AbortSignal.timeout(180000),
        headers:{Authorization:'Bearer '+token,...(body===undefined?{}:{'Content-Type':type})},
        body:body===undefined?undefined:type==='application/json'?JSON.stringify(body):body});
    } catch { throw new Error(label+' request could not complete; inspect release state before retrying.'); }
    const data = await response.json().catch(()=>({}));
    if (!response.ok) throw new Error(label+' failed (HTTP '+response.status+'): '+safeError(data,token));
    return data;
  }
  let editUrl;
  let committing=false;
  try {
    const edit = await call('Create edit',root+'/edits','POST',{});
    if (!edit.id) throw new Error('Play did not return an edit ID.');
    editUrl = root+'/edits/'+encodeURIComponent(edit.id);
    const all = (await call('List tracks',editUrl+'/tracks')).tracks ?? [];
    const matches = all.filter(t=>internalTrackIds.has(t.track));
    console.log('Track discovery: '+all.length+' tracks; '+matches.length+' exact internal-testing matches.');
    if (matches.length !== 1) throw new Error('Internal testing requires exactly one existing qa/internal track. Check Play Console.');
    const target=matches[0];
    const track=target.track;
    const encodedTrack=encodeURIComponent(track);
    console.log('Internal testing track identifier: '+track);
    console.log('Production release versions: '+JSON.stringify(summarize(all.find(t=>t.track==='production'))));
    console.log('Internal testing versions: '+JSON.stringify(summarize(target)));
    const bundles = (await call('List bundles',editUrl+'/bundles')).bundles ?? [];
    const existing = bundles.find(b=>Number(b.versionCode)===expected);
    if (existing && existing.sha256?.toLowerCase()!==hash) throw new Error('Expected versionCode already has a different or unverifiable bundle.');
    const candidateOnTarget = (target.releases ?? []).some(r=>hasCode(r)&&r.status==='completed');
    const lifecycleUrl = t => root+'/tracks/'+encodeURIComponent(t)+'/releases';
    if (candidateOnTarget && existing) {
      console.log('Exact bundle is already assigned to internal testing. No changes made.');
      const state=(await call('Check release lifecycle',lifecycleUrl(track))).releases ?? [];
      console.log('Candidate lifecycle: '+(state.find(r=>(r.activeArtifacts??[]).some(a=>Number(a.versionCode)===expected))?.releaseLifecycleState ?? 'not reported'));
      return;
    }
    if (all.some(t=>t.track!==track&&(t.releases??[]).some(hasCode))) throw new Error('Candidate version is already assigned to a non-internal track.');
    if (all.some(t=>(t.releases??[]).some(r=>(r.versionCodes??[]).some(v=>Number(v)>expected)))) throw new Error('A newer release exists; build a new candidate rather than overwrite it.');
    if ((target.releases??[]).some(r=>r.status!=='completed')) throw new Error('Internal testing has an unfinished release; refusing to overwrite.');
    // One-time preflight snapshot: run 51449823590 checked all five release
    // lifecycles on 2026-12-23 at 22:09Z. The only non-published release was
    // an empty custom testing draft. The lifecycle endpoint subsequently hit
    // quota, so require the same current track versions and a short time window.
    // Do not use this exception for subsequent candidates.
    const checkedAt=Date.parse('2026-12-23T22:09:33Z');
    if (Date.now()<checkedAt || Date.now()-checkedAt>15*60*1000) {
      throw new Error('Recent lifecycle preflight expired; wait for Play release-list quota to reset.');
    }
    const production=all.find(t=>t.track==='production');
    const exactCompleted=(t,version)=>JSON.stringify(summarize(t))===JSON.stringify([{status:'completed',versions:[String(version)]}]);
    if (all.length!==5||!exactCompleted(production,1068)||!exactCompleted(target,100)) {
      throw new Error('Current track versions differ from the recent lifecycle preflight; refusing to deploy.');
    }
    if (all.some(t=>(t.releases??[]).some(r=>r.status!=='completed'&&!(r.status==='draft'&&(r.versionCodes??[]).length===0&&t.track!==track&&t.track!=='production')))) {
      throw new Error('A track has a potentially conflicting release; refusing to deploy.');
    }
    console.log('Recent release-lifecycle preflight and current track versions agree. Preserving separate empty draft.');
    if (!existing) {
      const upload = await call('Upload AAB',mediaRoot+'/edits/'+encodeURIComponent(edit.id)+'/bundles?uploadType=media','POST',aab,'application/octet-stream');
      if (Number(upload.versionCode)!==expected || upload.sha256?.toLowerCase()!==hash) throw new Error('Play bundle version or checksum does not match the candidate.');
      console.log('Play verified uploaded versionCode '+expected+' and SHA-256.');
    }
    await call('Update internal track',editUrl+'/tracks/'+encodedTrack,'PUT',{
      track,releases:[{name:'1.3.4 RC1',versionCodes:[String(expected)],status:'completed',
        releaseNotes:[{language:'en-US',text:'Fixes Engineer Upgrade purchase and restore reliability, challenge workspace preservation and Android privacy controls.'}]}]
    });
    await call('Validate edit',editUrl+':validate','POST');
    console.log('Internal-only edit validated. Committing with existing review protected.');
    committing=true;
    // Never cancel an existing review. Do not retry an ambiguous commit.
    await call('Commit edit',editUrl+':commit?changesInReviewBehavior=ERROR_IF_IN_REVIEW','POST');
    editUrl=undefined;
    console.log('Google Play accepted the internal testing release.');
    // Release lifecycle endpoint is currently rate-limited. Verify committed
    // track assignment and production version through a new read-only edit.
    const verification=await call('Open verification edit',root+'/edits','POST',{});
    if (!verification.id) throw new Error('Commit accepted but verification edit was not returned.');
    const verifyUrl=root+'/edits/'+encodeURIComponent(verification.id);
    try {
      const current=(await call('Verify track assignment',verifyUrl+'/tracks')).tracks??[];
      const verified=current.find(t=>t.track===track);
      if (!(verified?.releases??[]).some(r=>hasCode(r)&&r.status==='completed')) throw new Error('Commit accepted but candidate assignment not visible. Check Play Console; do not upload again.');
      if (!exactCompleted(current.find(t=>t.track==='production'),1068)) throw new Error('Unexpected production track version after commit; inspect Play Console.');
      console.log('Verified committed internal candidate version '+expected+'; production remains version 1068. Tester availability not verified.');
    } finally {
      await call('Discard read-only verification edit',verifyUrl,'DELETE').catch(()=>console.log('Verification edit cleanup could not be confirmed; it will expire.'));
    }
  } finally {
    if (editUrl && !committing) {
      await call('Discard uncommitted edit',editUrl,'DELETE').catch(()=>console.log('Uncommitted edit cleanup could not be confirmed; it will expire.'));
    }
  }
}
main().catch(error=>{console.error(error.message);process.exitCode=1;});
