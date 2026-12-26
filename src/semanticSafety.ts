import type { Action, Node, Scene } from './scene';

export type CommandSource = 'typed' | 'legacy' | 'livekit';

export type SemanticSafetyInput = {
  transcript: string;
  source: CommandSource;
  scene: Scene;
  selection: { nodeId: string | null; nodeIds: string[]; edgeId: string | null };
  lastApplied: { command: string; actions: Action[]; after: Scene } | null;
};

export type SemanticSafetyDecision =
  | { kind: 'allow' }
  | { kind: 'reject'; code: 'destructive_voice' | 'unsupported_style' | 'invalid_operation'; reason: string }
  | {
      kind: 'clarify_label';
      proposedLabel: string;
      suggestedLabels: string[];
      question: string;
      mode: 'add' | 'replace';
      previousLabel?: string;
    }
  | {
      kind: 'clarify_reference';
      heardReference: string;
      candidateIds: string[];
      candidateLabels: string[];
      question: string;
    };

export type LabelClarificationState = {
  kind: 'confirm_label';
  proposedLabel: string;
  suggestedLabels: string[];
  question: string;
  command: string;
  mode: 'add' | 'replace';
  previousLabel?: string;
};

export type ReferenceClarificationState = {
  kind: 'confirm_reference';
  heardReference: string;
  candidateIds: string[];
  candidateLabels: string[];
  question: string;
  command: string;
};

const SUPPORTED_COLORS = new Set(['red', 'blue', 'green', 'orange', 'purple', 'pink', 'yellow', 'gray', 'grey']);
const SUPPORTED_SHAPES = new Set(['rectangle', 'ellipse', 'oval', 'diamond', 'cylinder']);
const VALID_MAKE_KEYWORDS = new Set([
  ...SUPPORTED_COLORS,
  ...SUPPORTED_SHAPES,
  'easier',
  'nicer',
  'better',
  'prettier',
  'container',
  'root',
  'central',
  'main',
  'inherit',
  'architecture',
  'flowchart',
  'mindmap',
  'hierarchy',
  'brainstorming',
  'mixed',
  'notes',
  'note',
  'process',
  'decision',
  'start',
  'end',
  'topic',
  'component',
  'database',
  'group',
]);

const TECHNICAL_HEAD_NOUNS = new Set([
  'service', 'api', 'gateway', 'database', 'db', 'cache', 'queue', 'worker', 'store',
  'engine', 'proxy', 'broker', 'router', 'server', 'client', 'ui', 'app', 'layer',
  'pipeline', 'module', 'handler', 'manager', 'controller', 'bus', 'hub', 'index',
  'cluster', 'node', 'balancer', 'bucket', 'vault', 'scheduler', 'monitor', 'logger',
  'frontend', 'backend', 'replica', 'shard', 'storage', 'registry', 'portal', 'dashboard',
  'webhook', 'auth', 'billing', 'checkout', 'orders', 'payments', 'inventory', 'users',
  'search', 'analytics', 'notifications', 'ledger', 'topic', 'stream', 'function',
  'job', 'cron', 'task', 'cdn', 'mesh', 'ingress', 'egress', 'firewall', 'lb', 'mq',
]);

export const TECHNICAL_VOCABULARY = [
  'Redis', 'Kafka', 'PostgreSQL', 'Postgres', 'MongoDB', 'MySQL', 'SQLite', 'DynamoDB',
  'Cassandra', 'Elasticsearch', 'RabbitMQ', 'SQS', 'SNS', 'PubSub', 'Nginx', 'Envoy',
  'GraphQL', 'gRPC', 'REST API', 'WebSocket', 'Kubernetes', 'Docker', 'FastAPI', 'Django',
  'Flask', 'Express', 'NestJS', 'React', 'Next.js', 'Node.js', 'Frontend', 'Backend',
  'API Gateway', 'Auth Service', 'Authentication Service', 'Order Service', 'Payment Service',
  'Billing Service', 'User Service', 'Notification Service', 'Inventory Service', 'Search Service',
  'Load Balancer', 'Database', 'Cache', 'Queue', 'Worker', 'CDN', 'OAuth', 'JWT', 'S3',
  'Cloudflare', 'Prometheus', 'Grafana', 'Terraform', 'Vault', 'Consul', 'Zookeeper',
  'Temporal', 'Airflow', 'Spark', 'Flink', 'ClickHouse', 'Snowflake', 'BigQuery', 'Superset',
  'Orders', 'Payments', 'Checkout', 'Billing', 'Inventory', 'Analytics', 'Notifications',
  'Users', 'Search', 'Ledger', 'Dashboard', 'Portal', 'Webhook', 'Storage', 'Registry',
  'Ingress', 'Proxy', 'Broker', 'Router', 'Server', 'Client', 'Scheduler', 'Monitor',
  'Logger', 'Replica', 'Shard', 'Bucket', 'Cluster', 'Pipeline', 'Gateway', 'API', 'DB',
];

const ASR_CONFUSION_INDEX: Record<string, string[]> = {
  Redis: ['radish', 'radix', 'raisins', 'raisin', 'reddish', 'red is', 'read this', 'readdis', 'rediss'],
  Kafka: ['kafta', 'cafka', 'cough car', 'kaf ka', 'kavka'],
  Nginx: ['engine x', 'engines', 'in jinx', 'n ginx'],
  PostgreSQL: ['post gress', 'post grace', 'postgre', 'postgres sql', 'postgress'],
  MongoDB: ['mango db', 'mongo db', 'mangled db'],
  GraphQL: ['graph ql', 'graph cool', 'graph kill'],
  gRPC: ['g rpc', 'gr pc', 'gee rpc'],
  OAuth: ['oh auth', 'o off', 'oath', 'zero auth'],
  Kubernetes: ['cooper netties', 'kuber netis', 'kuber netties', 'cube er netties'],
  RabbitMQ: ['rabbit mq', 'rabbit queue', 'rabid mq'],
  FastAPI: ['fast api', 'first api', 'past api'],
  'Auth Service': ['off service', 'odd service', 'earth service', 'art service', 'ought service'],
  'API Gateway': ['a p i gateway', 'happy gateway', 'api get away', 'api getway'],
};

const CONFUSION_LOOKUP = new Map<string, string[]>();
for (const [canonical, variants] of Object.entries(ASR_CONFUSION_INDEX)) {
  for (const variant of variants) {
    const key = normalizePhrase(variant);
    const list = CONFUSION_LOOKUP.get(key) ?? [];
    if (!list.includes(canonical)) list.push(canonical);
    CONFUSION_LOOKUP.set(key, list);
  }
}

const TECHNICAL_VOCAB_SET = new Set(TECHNICAL_VOCABULARY.map((term) => normalizePhrase(term)));

function normalizePhrase(value: string): string {
  return value
    .toLowerCase()
    .replace(/\bfront[\s-]?end\b/g, 'frontend')
    .replace(/^(?:the|a|an)[.,]?\s+/i, '')
    .replace(/[.,!?;:]+$/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

export function phoneticKey(word: string): string {
  let s = word.toLowerCase().replace(/[^a-z0-9]/g, '');
  if (!s) return '';
  s = s
    .replace(/^(?:kn|gn|pn)/, 'n')
    .replace(/^wr/, 'r')
    .replace(/ph/g, 'f')
    .replace(/ck|q/g, 'k')
    .replace(/x/g, 'ks')
    .replace(/sh|ch|zh/g, 's')
    .replace(/dg/g, 'j')
    .replace(/z/g, 's')
    .replace(/c(?=[eiy])/g, 's')
    .replace(/c/g, 'k');
  const first = s[0];
  let rest = s.slice(1).replace(/[aeiouyw]/g, '');
  const collapsed = (first + rest).replace(/(.)\1+/g, '$1');
  return collapsed;
}

export function levenshtein(a: string, b: string): number {
  const m = a.length;
  const n = b.length;
  if (!m) return n;
  if (!n) return m;
  const prev = new Array<number>(n + 1);
  const curr = new Array<number>(n + 1);
  for (let j = 0; j <= n; j++) prev[j] = j;
  for (let i = 1; i <= m; i++) {
    curr[0] = i;
    for (let j = 1; j <= n; j++) {
      const cost = a[i - 1] === b[j - 1] ? 0 : 1;
      curr[j] = Math.min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost);
    }
    for (let j = 0; j <= n; j++) prev[j] = curr[j];
  }
  return prev[n];
}

export function similarityScore(a: string, b: string): number {
  const left = normalizePhrase(a);
  const right = normalizePhrase(b);
  if (!left || !right) return 0;
  if (left === right) return 1;
  const maxLen = Math.max(left.length, right.length);
  return 1 - levenshtein(left, right) / maxLen;
}

function phrasePhoneticKey(phrase: string): string {
  return normalizePhrase(phrase)
    .split(/\s+/)
    .map(phoneticKey)
    .filter(Boolean)
    .join(' ');
}

function scoreCandidate(heard: string, candidate: string): number {
  const h = normalizePhrase(heard);
  const c = normalizePhrase(candidate);
  if (!h || !c || h === c) return 0;
  const directConfusions = CONFUSION_LOOKUP.get(h);
  if (directConfusions?.some((item) => normalizePhrase(item) === c)) return 0.99;

  const charSim = similarityScore(h, c);
  const pH = phrasePhoneticKey(h);
  const pC = phrasePhoneticKey(c);
  const phonSim = pH && pC ? 1 - levenshtein(pH, pC) / Math.max(pH.length, pC.length) : 0;
  const exactPhonetic = pH.length >= 2 && pH === pC ? 0.9 : 0;
  return Math.max(charSim, phonSim * 0.92, exactPhonetic);
}

export function findTechnicalCandidates(label: string, scene: Scene): string[] {
  const normLabel = normalizePhrase(label);
  if (!normLabel) return [];
  const pool = new Map<string, string>();
  for (const term of TECHNICAL_VOCABULARY) pool.set(normalizePhrase(term), term);
  for (const node of scene.nodes) pool.set(normalizePhrase(node.label), node.label);
  for (const group of scene.groups || []) pool.set(normalizePhrase(group.name), group.name);
  for (const container of scene.containers || []) pool.set(normalizePhrase(container.name), container.name);

  if (pool.has(normLabel)) return [];

  const ranked: { term: string; score: number }[] = [];
  for (const [key, display] of pool.entries()) {
    if (key === normLabel) continue;
    const score = scoreCandidate(normLabel, display);
    if (score >= 0.68) {
      ranked.push({ term: display, score });
    }
  }
  ranked.sort((a, b) => b.score - a.score || a.term.length - b.term.length);
  const seen = new Set<string>();
  const top: string[] = [];
  for (const item of ranked) {
    const key = normalizePhrase(item.term);
    if (seen.has(key)) continue;
    seen.add(key);
    top.push(item.term);
    if (top.length >= 3) break;
  }
  return top;
}

export function findCanvasCandidates(ref: string, scene: Scene): Node[] {
  const normRef = normalizePhrase(ref);
  if (!normRef) return [];
  const ranked: { node: Node; score: number }[] = [];
  for (const node of scene.nodes) {
    const nodeNorm = normalizePhrase(node.label);
    if (!nodeNorm) continue;
    if (nodeNorm === normRef || nodeNorm.includes(normRef) || normRef.includes(nodeNorm)) {
      return [];
    }
    const score = scoreCandidate(normRef, node.label);
    if (score >= 0.65) {
      ranked.push({ node, score });
    }
  }
  ranked.sort((a, b) => b.score - a.score || a.node.x - b.node.x);
  return ranked.slice(0, 3).map((item) => item.node);
}

function isKnownTechnicalOrExisting(label: string, scene: Scene): boolean {
  const normalized = normalizePhrase(label);
  if (!normalized) return true;
  if (TECHNICAL_VOCAB_SET.has(normalized)) return true;
  if (scene.nodes.some((node) => normalizePhrase(node.label) === normalized)) return true;
  if (scene.groups?.some((group) => normalizePhrase(group.name) === normalized)) return true;
  if (scene.containers?.some((container) => normalizePhrase(container.name) === normalized)) return true;
  const words = normalized.split(/\s+/);
  if (words.length >= 2 && words.some((word) => TECHNICAL_HEAD_NOUNS.has(word))) return true;
  if (words.length === 1 && TECHNICAL_HEAD_NOUNS.has(words[0])) return true;
  return false;
}

function isNegatedCommand(text: string): boolean {
  return /\b(?:do not|don't|dont|never|should not|shouldn't|must not|can't|cannot)\s+(?:(?:want|need)\s+to\s+)?(?:please\s+)?(?:create|add|make|connect|disconnect|link|rename|move|place|put|delete|remove|reverse|label|group|undo|redo|insert|clear|arrange|hatao|wapas)\b/i.test(
    text
  );
}

function isPronounOrDescriptor(ref: string): boolean {
  const normalized = normalizePhrase(ref);
  if (!normalized) return true;
  if (/^(?:this|that|it|these|those|selected|last)(?:\s+(?:one|node|box|block|component|arrow|edge|connection|ones|nodes|blocks|services|components))?$/i.test(normalized)) {
    return true;
  }
  if (/^(?:first|second|third|leftmost|rightmost|topmost|bottommost)\b/i.test(normalized)) return true;
  if (/\b(?:inside|in|within|container|group)\b/i.test(normalized)) return true;
  return false;
}

function existingReferenceMentions(transcript: string): string[] {
  const cleaned = transcript.trim().replace(/[.!?]+$/, '');
  let match = cleaned.match(/^(?:please\s+)?(?:connect|link)\s+(.+?)\s+(?:to|with)\s+(.+)$/i);
  if (match && !/\band\b/i.test(match[2])) return [match[1], match[2]];

  match = cleaned.match(/^(?:please\s+)?(?:move|place|put)\s+(.+?)\s+(?:above|below|left of|right of|to the left of|to the right of|before|after)\s+(.+)$/i);
  if (match) return [match[1], match[2]];

  match = cleaned.match(/^(?:please\s+)?(?:make|color|colour)\s+(.+?)\s+(red|blue|green|orange|purple|pink|yellow|gray|grey)$/i);
  if (match) return [match[1]];

  match = cleaned.match(/^(?:please\s+)?(?:make|turn|change)\s+(.+?)\s+(?:into\s+)?(?:an?\s+)?(rectangle|ellipse|oval|diamond|cylinder)$/i);
  if (match) return [match[1]];

  match = cleaned.match(/^(?:please\s+)?(?:rename|call)\s+(.+?)\s+(?:to|as)\s+(.+)$/i);
  if (match) return [match[1]];

  return [];
}

function checkReferenceMatches(transcript: string, scene: Scene): SemanticSafetyDecision | null {
  if (!scene.nodes.length) return null;
  const refs = existingReferenceMentions(transcript);
  for (const rawRef of refs) {
    const ref = rawRef.replace(/^(?:the|a|an)[.,]?\s+/i, '').trim();
    if (isPronounOrDescriptor(ref)) continue;
    const normRef = normalizePhrase(ref);
    if (scene.groups?.some((group) => normalizePhrase(group.name) === normRef)) continue;
    if (scene.containers?.some((container) => normalizePhrase(container.name) === normRef)) continue;
    const direct = scene.nodes.some((node) => {
      const nodeNorm = normalizePhrase(node.label);
      return nodeNorm === normRef || nodeNorm.includes(normRef) || normRef.includes(nodeNorm);
    });
    if (direct) continue;
    const candidates = findCanvasCandidates(ref, scene);
    if (candidates.length > 0) {
      const candidateLabels = candidates.map((node) => node.label);
      const formatted =
        candidateLabels.length === 1
          ? `“${candidateLabels[0]}”`
          : candidateLabels.map((label) => `“${label}”`).join(', ');
      return {
        kind: 'clarify_reference',
        heardReference: ref,
        candidateIds: candidates.map((node) => node.id),
        candidateLabels,
        question: `I didn’t find “${ref}” on the canvas. Did you mean ${formatted}?`,
      };
    }
  }
  return null;
}

function checkVoiceLabel(
  rawLabel: string,
  scene: Scene,
  mode: 'add' | 'replace',
  previousLabel?: string
): SemanticSafetyDecision | null {
  const label = rawLabel.replace(/^(?:the|a|an)[.,]?\s+/i, '').trim().replace(/[.!?]+$/, '');
  if (!label) return null;
  if (isKnownTechnicalOrExisting(label, scene)) return null;

  const suggestedLabels = findTechnicalCandidates(label, scene);
  if (suggestedLabels.length > 0) {
    const primary = suggestedLabels[0];
    const question =
      mode === 'replace' && previousLabel
        ? `I heard “${label}”. Did you mean “${primary}” instead of “${previousLabel}”? Say or type “${primary}”, or “keep ${label}” to use it as heard.`
        : `I heard “${label}”. Did you mean “${primary}”? Say or type “${primary}” to use it, or “keep ${label}” to create “${label}” as heard.`;
    return {
      kind: 'clarify_label',
      proposedLabel: label,
      suggestedLabels,
      question,
      mode,
      ...(previousLabel ? { previousLabel } : {}),
    };
  }

  const singleWord = label.split(/\s+/).length === 1;
  const diagramType = scene.context.type;
  if (singleWord && (diagramType === 'architecture' || diagramType === 'mixed')) {
    return {
      kind: 'clarify_label',
      proposedLabel: label,
      suggestedLabels: [],
      question: `Preview: add “${label}” as a new component? Say or type “confirm” to add it, or “cancel” to skip.`,
      mode,
      ...(previousLabel ? { previousLabel } : {}),
    };
  }

  return null;
}

export function evaluateSemanticSafety(input: SemanticSafetyInput): SemanticSafetyDecision {
  const text = input.transcript.trim();
  if (!text) return { kind: 'allow' };

  // 1. Negated commands stay on the existing invalid-command rejection path.
  if (isNegatedCommand(text)) {
    return { kind: 'allow' };
  }

  // 2. Destructive voice edits require typed confirmation (undo/redo stay allowed).
  if (
    input.source === 'livekit' &&
    /\b(?:delete|remove|clear|wipe|disconnect|unlink)\b/i.test(text)
  ) {
    return {
      kind: 'reject',
      code: 'destructive_voice',
      reason: 'Destructive voice edit needs a typed confirmation.',
    };
  }

  // 3. Unsupported style edits (e.g., "Make this believe." -> rejected clearly).
  const cleaned = text.replace(/[.!?]+$/, '');
  if (!/\bmake\s+me\s+(?:a|an|the)\s+/i.test(cleaned)) {
    const styleMatch = cleaned.match(
      /^(?:please\s+)?(?:make|color|colour|turn|change)\s+(?:the\s+)?(.+?)\s+(?:into\s+|to\s+)?(?:an?\s+)?([a-z]+)$/i
    );
    if (styleMatch) {
      const targetPhrase = styleMatch[1].trim().toLowerCase();
      const word = styleMatch[2].toLowerCase();
      const isDiagramMeta =
        /\b(?:diagram|canvas|layout|container|mind\s*map|flow\s*chart|hierarchy|brainstorm)\b/.test(
          targetPhrase
        );
      if (!isDiagramMeta && !VALID_MAKE_KEYWORDS.has(word)) {
        return {
          kind: 'reject',
          code: 'unsupported_style',
          reason: `Unsupported style “${styleMatch[2]}”. Use a supported color (red, blue, green, orange, purple, pink, yellow, gray) or shape (rectangle, ellipse, diamond, cylinder).`,
        };
      }
    }
  }

  // 4. Existing-element reference check (clarify phonetic near-misses instead of failing or guessing).
  if (input.source !== 'typed') {
    const refDecision = checkReferenceMatches(text, input.scene);
    if (refDecision) return refDecision;
  }

  // 5. Correction replacement check (e.g. "No. Use radix instead." after "Add Kafka").
  if (
    input.source !== 'typed' &&
    input.lastApplied &&
    input.lastApplied.after === input.scene &&
    input.lastApplied.actions.length === 1 &&
    input.lastApplied.actions[0].type === 'ADD_NODE'
  ) {
    const correctionMatch = cleaned.match(
      /^(?:wait\b[,!:\s]*)?(?:no|actually|sorry)\b[.,!:\s]*(?:use|add|create|make it|put)\s+(.+?)(?:\s+instead(?:\s+of\s+(.+?))?)?$/i
    );
    if (correctionMatch) {
      const previousLabel = input.lastApplied.actions[0].label;
      const decision = checkVoiceLabel(correctionMatch[1], input.scene, 'replace', previousLabel);
      if (decision) return decision;
    }
  }

  // 6. New component label safety check for voice ADD_NODE (typed commands always allow arbitrary custom names).
  if (input.source !== 'typed') {
    const addMatch = cleaned.match(/^(?:please\s+)?(?:add|create)\s+(.+)$/i);
    if (
      addMatch &&
      !/\b(?:container|inside|between|diagram|called|named|to|from)\b/i.test(addMatch[1])
    ) {
      const parts = addMatch[1]
        .split(/,\s*(?:and\s+)?|\s+and\s+/i)
        .map((part) => part.trim())
        .filter(Boolean);
      for (const part of parts) {
        const decision = checkVoiceLabel(part, input.scene, 'add');
        if (decision) return decision;
      }
    }
  }

  return { kind: 'allow' };
}

export function resolveClarificationAnswer(
  pending: LabelClarificationState | ReferenceClarificationState,
  answer: string
): { command: string } | { error: string } {
  const raw = answer.trim().replace(/[.!?]+$/, '');
  const lower = raw.toLowerCase();
  if (!raw) {
    return { error: 'Please answer the question or say “cancel”.' };
  }

  if (pending.kind === 'confirm_label') {
    let chosen: string | null = null;
    if (/^(?:yes|yeah|yep|confirm|ok|okay|correct|sure|use it|do it)$/i.test(lower)) {
      chosen = pending.suggestedLabels[0] ?? pending.proposedLabel;
    } else if (/^(?:keep(?:\s+it)?|as heard|keep\s+as\s+heard)$/i.test(lower)) {
      chosen = pending.proposedLabel;
    } else if (/^keep\s+(.+)$/i.test(raw)) {
      const keepMatch = raw.match(/^keep\s+(.+)$/i);
      chosen = keepMatch?.[1]?.trim() || pending.proposedLabel;
    } else {
      const suggested = pending.suggestedLabels.find(
        (label) => normalizePhrase(label) === normalizePhrase(raw)
      );
      chosen = suggested ?? raw;
    }
    if (!chosen || chosen.length > 80) {
      return { error: 'Please provide a short component name or say “cancel”.' };
    }
    return {
      command:
        pending.mode === 'replace' ? `No, use ${chosen} instead` : `Add ${chosen}`,
    };
  }

  // confirm_reference
  let selectedLabel: string | null = null;
  if (/^(?:yes|yeah|yep|confirm|ok|okay|correct|sure)$/i.test(lower) && pending.candidateLabels.length === 1) {
    selectedLabel = pending.candidateLabels[0];
  } else {
    const ord = lower.match(/^(?:the\s+)?(first|second|third|\d)(?:\s+one)?$/);
    if (ord) {
      const idx = { first: 0, second: 1, third: 2 }[ord[1] as 'first' | 'second' | 'third'] ?? Number(ord[1]) - 1;
      selectedLabel = pending.candidateLabels[idx] ?? null;
    } else {
      selectedLabel =
        pending.candidateLabels.find(
          (label) => normalizePhrase(label) === normalizePhrase(raw)
        ) ?? null;
    }
  }
  if (!selectedLabel) {
    return {
      error: `Please choose one of: ${pending.candidateLabels.map((label) => `“${label}”`).join(', ')}.`,
    };
  }
  const escaped = pending.heardReference.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const rewritten = pending.command.replace(new RegExp(escaped, 'i'), selectedLabel);
  return { command: rewritten };
}
