import type { Artifact } from './api';
import type { Draft } from './Engineering';
import { assetProof, validBoard } from './directory/model';

type Revision = { latest: Artifact; previous: Artifact; pending: boolean };

export function didNotPass(file: Artifact) {
  return file.review_status === 'REJECTED' || file.review_conclusion === 'UNVERIFIED';
}

function validVersion(value: string) {
  return /^[1-9]\d*$/.test(value) && Number.isSafeInteger(Number(value));
}

// An explicit relation can be present without enough evidence to choose a version.
// Unknown families stay accessible as individual files, never as verified successors.
export function deliveryRevisions(files: Artifact[], project: string, scope?: Draft) {
  const result = new Map<string, Revision | null>();
  const groups = new Map<string, Artifact[]>();
  const byId = new Map(files.map(file => [file.artifact_id, file]));
  const disputed = new Set<string>();
  for (const file of files) {
    if (!file.supersedes && !file.logical_artifact_id) continue;
    result.set(file.artifact_id, null);
    if (file.supersedes) {
      result.set(file.supersedes, null);
      const parent = byId.get(file.supersedes);
      if (parent && !didNotPass(file)) {
        const family = parent.logical_artifact_id ?? parent.artifact_id;
        if (family !== file.logical_artifact_id) disputed.add(family);
      }
    }
    if (file.logical_artifact_id) {
      const family = file.logical_artifact_id;
      result.set(family, null);
      if (!groups.has(family)) groups.set(family, []);
      groups.get(family)!.push(file);
    }
  }
  if (!scope || scope.revoked || !validBoard(scope, project) || byId.size !== files.length) return result;
  const orders = scope.board!.orders;
  // The board may already know about a newer submission than this archive response.
  if (orders.some(o => o.deliveries.some(id => byId.get(id)?.attempt_id !== o.attempt_id))) return result;

  for (const [family, revisions] of groups) {
    const first = byId.get(family);
    if (disputed.has(family) || !first || first.supersedes || first.logical_artifact_id ||
        first.project_id !== project || !validVersion(first.version) || didNotPass(first)) continue;
    // Version numbers need not be consecutive after a rejected attempt.
    const chain = revisions.filter(file => !didNotPass(file))
      .sort((a, b) => Number(a.version) - Number(b.version));
    if (!chain.length || !chain.every((file, i) => {
      const previous = chain[i-1] ?? first;
      return file.project_id === project && file.supersedes === previous.artifact_id &&
        ['AI_REVIEWED', 'APPROVED'].includes(previous.review_status ?? '') &&
        file.name === previous.name && file.sha256 && previous.sha256 && file.sha256 !== previous.sha256 &&
        validVersion(file.version) && Number(file.version) > Number(previous.version);
    })) continue;
    const latest = chain[chain.length-1];
    if (!latest.attempt_id) continue;
    const proof = assetProof(scope, latest.artifact_id, latest.attempt_id);
    const sources = orders.filter(o => o.deliveries.includes(latest.artifact_id));
    if (!proof || sources.length !== 1) continue;
    const pending = latest.review_status === 'PENDING';
    if (pending ? !!latest.review_conclusion || sources[0].phase !== 'SUBMITTED' || !!sources[0].review_id :
        sources[0].phase !== 'DONE' || !proof.reviewed || !['AI_REVIEWED','APPROVED'].includes(latest.review_status ?? '')) continue;
    const revision = {latest, previous: chain[chain.length-2] ?? first, pending};
    for (const file of [first, ...chain]) result.set(file.artifact_id, revision);
  }
  return result;
}
