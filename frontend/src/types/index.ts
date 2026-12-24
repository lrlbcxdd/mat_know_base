// ─── Domain entities ─────────────────────────────────────────────────────────

export interface Project {
  project_id: string
  label: string | null
  source_path: string | null
  file_count: number
  asset_count: number
  processing_status: string
  frame_status: string | null
  workflow_status: string
  workflow_version: number | null
  created_at: string
  group_id?: string | null
}

export interface ProjectGroup {
  group_id: string
  name: string
  description: string | null
  color: string | null
  display_order: number
  project_count: number
  created_at: string | null
  updated_at: string | null
}

export interface ProjectGroupCreatePayload {
  name: string
  description?: string | null
  color?: string | null
  display_order?: number | null
}

export type ProjectGroupUpdatePayload = Partial<ProjectGroupCreatePayload>

export interface Asset {
  asset_id: string
  filename: string
  mime_type: string | null
  size_bytes: number
  sha256?: string
  status?: string
  created_at?: string
}

export interface ProcessedAsset {
  processed_asset_id: string
  asset_id: string
  filename: string | null
  primary_relpath?: string | null
  processing_type: string
  output_format: string
  artifact_count: number
  created_at: string
}

export interface Frame {
  project_id: string
  frame_id: string | null
  status: string
  extraction_version: number
  extracted_at: string | null
  extraction_summary: string | null
  times_checked: number
  created_at: string | null
  updated_at: string | null
  // list endpoint returns summary fields only; detail endpoint adds:
  content: Record<string, unknown> | null
  source_metadata: Record<string, unknown> | null
  agent_annotations: {
    clarifications?: Array<Record<string, unknown>>
    resolved_feedback?: Array<Record<string, unknown>>
  } | null
}

export interface ExtractionPass {
  pass_id: string
  pass_number: number
  pass_type: string
  changes_made: Record<string, number> | null
  agent_notes: string | null
  created_at: string
}

export interface Projection {
  projection_id: string
  space_id: string
  frame_id: string
  project_id: string
  status: string
  agent_notes: string | null
  extracted_at: string | null
  created_at: string
  space_version: number
  source_type?: string
  times_reviewed: number
  review_notes: string | null
  reviewed_at: string | null
  data: Record<string, unknown>
  /** Non-null when this projection has been superseded by a newer review. */
  superseded_by_id: string | null
  /** List of projection IDs this row consolidated (set on the NEW reviewed row). */
  supersedes_ids: string[] | null
}

export interface Space {
  space_id: string
  name: string
  description: string
  domain: string
  purpose?: string
  extraction_schema: Record<string, unknown>
  system_prompt?: string
  field_descriptions?: Record<string, unknown>
  review_prompt?: string | null
  review_trackable?: boolean
  review_allow_search?: boolean
  review_search_tools?: string[]
  post_processors?: PostProcessorProfile[]
  version?: number
  created_at?: string | null
  updated_at?: string | null
}

export interface PostProcessorProfile {
  id: string
  name: string
  description?: string
  prompt?: string | null
  tool_groups: string[]
  skill_ids?: string[]
  script?: {
    script_id: string
    timeout_seconds?: number
  } | null
  output_columns?: Array<{ name: string; description?: string }>
  enabled?: boolean
}

export interface PostProcessorScript {
  script_id: string
  name: string
  filename: string
  created_at?: string | null
}

export interface CustomSkill {
  skill_id: string
  name: string
  slug: string
  description: string | null
  source_type: string
  file_count: number
  metadata: {
    files?: string[]
    [key: string]: unknown
  }
  skill_md?: string
  storage_path?: string
  created_at?: string | null
  updated_at?: string | null
}

export interface SpaceCreatePayload {
  name: string
  domain: string
  extraction_schema: Record<string, unknown>
  system_prompt: string
  field_descriptions?: Record<string, unknown>
  description?: string
  purpose?: string
  review_prompt?: string | null
  review_trackable?: boolean
  review_allow_search?: boolean
  review_search_tools?: string[]
  post_processors?: PostProcessorProfile[]
}

export type SpaceUpdatePayload = Partial<SpaceCreatePayload> & { name?: string }

export interface FeedbackItem {
  feedback_id: string
  source_agent: string
  source_projection_id: string | null
  target_frame_id: string | null
  target_project_id: string | null
  category: string
  field_path: string | null
  question: string
  context: string | null
  status: string
  resolution_notes: string | null
  resolved_by: string | null
  resolved_at: string | null
  created_at: string
}

export interface Job {
  job_id: string
  kind: string
  label: string
  status: 'QUEUED' | 'PENDING' | 'RUNNING' | 'COMPLETED' | 'FAILED' | 'CANCELLED'
  project_id: string | null
  result: Record<string, unknown> | null
  error: string | null
  current_message: string | null
  events: Array<{
    message: string
    stage?: string
    tool?: string
    label?: string
    action?: string
    filename?: string
    asset_id?: string
    payload?: unknown
    timestamp?: string
  }>
  created_at: string
  updated_at: string
}

export interface GraphConcept {
  // label is used as the unique identifier
  label: string
  aliases?: string[]
  source_project_ids?: string[]
  source_frame_ids?: string[]
  knowledge_refs?: Array<Record<string, unknown>>
  // computed / optional enrichment:
  review_count?: number
  modification_count?: number
  degree?: number
}

export interface GraphRelation {
  source: string   // concept label
  target: string   // concept label
  relation: string // relation type name
  evidence_level?: number  // 1-4
  source_project_id?: string
  source_frame_id?: string
  knowledge_ref?: Record<string, unknown>
  review_count?: number
  modification_count?: number
}

export interface KnowledgeGraph {
  concepts: GraphConcept[]
  relations: GraphRelation[]
}

export interface GraphPayload {
  graph: KnowledgeGraph
  projection_count: number
}

export interface RawWorkflowNode {
  node_id: string
  raw_name: string
  node_kind_guess: 'object' | 'operation' | 'planning' | 'reasoning' | 'unknown'
  canonical_name?: string
  card_id?: string | null
  node_kind?: 'object' | 'operation' | 'planning' | 'reasoning' | 'unknown'
  semantic_type?: string | null
  parameters?: Record<string, unknown>
  identity?: Record<string, unknown>
  state?: Record<string, unknown>
  role?: Record<string, unknown>
  context?: Record<string, unknown>
  unparsed_modifiers?: string[]
  ontology_status?: 'matched' | 'candidate' | 'unmapped'
  attributes_explicitly_mentioned: Record<string, unknown>
  evidence_text: string
  paper_location: Record<string, unknown>
  confidence: number
}

export interface RawWorkflowEdge {
  edge_id: string
  source_node: string
  target_node: string
  relation_type: string
  evidence_text: string
  paper_location?: Record<string, unknown> | null
  confidence: number
}

export interface RawWorkflowGraph {
  schema_version: string
  paper_id: string
  extraction_id: string
  nodes: RawWorkflowNode[]
  edges: RawWorkflowEdge[]
  ontology_version?: string | null
  reproducibility?: {
    level: 'complete' | 'approximate' | 'insufficient' | 'not_applicable'
    missing_details: string[]
    assumptions: string[]
    notes?: string | null
  }
  unresolved_information?: Record<string, unknown>[]
}

export interface RawWorkflowVersion {
  extraction_id: string
  project_id: string
  version: number
  schema_version: string
  extractor_version: string
  status: string
  record_status: string
  supersedes_extraction_id: string | null
  model: string | null
  provenance: Record<string, unknown>
  error: string | null
  review_flags?: Array<{ type: string; item_type?: string; item_id?: string }>
  created_at: string | null
  extracted_at: string | null
  has_checkpoint?: boolean
  checkpoint_summary?: string | null
  checkpoint_updated_at?: string | null
  resumable?: boolean
  node_count?: number
  edge_count?: number
  graph?: RawWorkflowGraph | null
}

export interface CanonicalWorkflowNode {
  node_id: string
  label: string
  node_kind: 'object' | 'operation'
  object_schema?: string | null
  operation_template_id?: string | null
  attributes: Record<string, unknown>
  raw_node_ids: string[]
}

export interface CanonicalWorkflowGraph {
  schema_version: string
  canonicalization_id: string
  paper_id: string
  raw_extraction_id: string
  nodes: CanonicalWorkflowNode[]
  edges: Array<{ edge_id: string; source_node: string; target_node: string; relation_type: string; raw_edge_ids: string[] }>
  raw_to_canonical_mappings: Array<Record<string, unknown>>
  unmatched_raw_information: Array<Record<string, unknown>>
  granularity_mappings: Array<Record<string, unknown>>
  proposed_schema_updates: Array<Record<string, unknown>>
}

export interface CanonicalWorkflowVersion {
  canonicalization_id: string
  project_id: string
  raw_extraction_id: string
  version: number
  schema_version: string
  canonicalizer_version: string
  status: string
  model: string | null
  provenance: Record<string, unknown>
  error: string | null
  created_at: string | null
  canonicalized_at: string | null
  has_checkpoint?: boolean
  checkpoint_summary?: string | null
  checkpoint_updated_at?: string | null
  resumable?: boolean
  node_count?: number
  edge_count?: number
  graph?: CanonicalWorkflowGraph | null
}

export type SchemaProposalStatus = 'pending' | 'revision_requested' | 'approved' | 'rejected'

export interface WorkflowSchemaStatus {
  schema_version: string
  version_number: number
  status: string
  change_summary: string | null
  created_by: string
  created_at: string | null
  object_schema_count: number
  operation_template_count: number
  card_count?: number
  granularity_relation_count: number
  proposal_counts: Record<string, number>
  pending_recanonicalizations: number
}

export interface SchemaProposal {
  proposal_id: string
  proposal_type: string
  status: SchemaProposalStatus
  payload: Record<string, unknown>
  evidence_workflow_ids: string[]
  analysis: Record<string, unknown>
  rationale: string | null
  base_schema_version: string
  created_by: string
  reviewed_by: string | null
  reviewer_notes: string | null
  reviewed_at: string | null
  created_at: string | null
  validation_errors: string[]
  revision_count: number
}

export interface SchemaProposalReviewResult {
  proposal_id: string
  status: SchemaProposalStatus
  schema_version?: string
  recanonicalization_scheduled?: number
  rebased_from_schema?: string | null
  queues_created?: number
  queues_updated?: number
  duplicate_queues_removed?: number
}

export interface SchemaProposalRevision {
  revision_id: string
  revision_number: number
  payload: Record<string, unknown>
  evidence_workflow_ids: string[]
  analysis: Record<string, unknown>
  rationale: string | null
  author: string
  author_type: 'agent' | 'human' | 'system'
  change_note: string | null
  validation_errors: string[]
  created_at: string | null
}

export interface WorkflowMaintenanceTask {
  task_id: string
  project_id: string
  task_type: 'reextract' | 'recanonicalize'
  reason: string
  scope: Record<string, unknown>
  status: string
  target_schema_version: string | null
  result: Record<string, unknown>
  error: string | null
}

// ─── Upload types ─────────────────────────────────────────────────────────────

export interface UploadFileEntry {
  name: string
  relativePath: string
  uploadPath: string
}

export interface UploadProject {
  name: string
  upload_id: string
  files: UploadFileEntry[]
  /** False when the user manually edited the name in the upload preview.
   *  Defaults to true (auto-generated) so the backend can later auto-rename
   *  the project from the extracted paper title. */
  name_auto?: boolean
}

export interface UploadExpandFile {
  uploadPath: string
  size: number
}

export interface UploadExpandResponse {
  files: UploadExpandFile[]
  extracted: Array<{ archive: string; count: number }>
  failed: Array<{ archive: string; error: string }>
}

// ─── UI ───────────────────────────────────────────────────────────────────────

export type Page = 'assistant' | 'projects' | 'frames' | 'graph' | 'projections' | 'feedback' | 'spaces' | 'skills' | 'settings' | 'traces' | 'bench' | 'costs'
