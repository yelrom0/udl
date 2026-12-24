BEGIN TRANSACTION;
CREATE TABLE download_record (
	id CHAR(32) NOT NULL, 
	url VARCHAR NOT NULL, 
	site_key VARCHAR NOT NULL, 
	strategy_id CHAR(32), 
	tool VARCHAR, 
	status VARCHAR NOT NULL, 
	output_dir VARCHAR, 
	files JSON NOT NULL, 
	size_bytes BIGINT NOT NULL, 
	started_at DATETIME NOT NULL, 
	finished_at DATETIME, 
	error JSON, 
	PRIMARY KEY (id)
);
CREATE TABLE record_access_token (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	user VARCHAR NOT NULL, 
	user_id CHAR(32) NOT NULL, 
	prefix VARCHAR NOT NULL, 
	hash VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_access_token_hash UNIQUE (hash)
);
CREATE TABLE record_account (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	integration VARCHAR NOT NULL, 
	name VARCHAR NOT NULL, 
	status VARCHAR NOT NULL, 
	enabled BOOLEAN NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_account_integration_name UNIQUE (integration, name)
);
CREATE TABLE record_action (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	name VARCHAR NOT NULL, 
	plugin VARCHAR NOT NULL, 
	enabled BOOLEAN NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_action_name UNIQUE (name)
);
CREATE TABLE record_ai_provider (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	name VARCHAR NOT NULL, 
	plugin VARCHAR NOT NULL, 
	enabled BOOLEAN NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_ai_provider_name UNIQUE (name)
);
CREATE TABLE record_event (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	type VARCHAR NOT NULL, 
	source VARCHAR NOT NULL, 
	account_id CHAR(32), 
	status VARCHAR NOT NULL, 
	dedupe_key VARCHAR, 
	caused_by CHAR(32), 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_event_type_dedupe_key UNIQUE (type, dedupe_key)
);
CREATE TABLE record_fetch_batch (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	status VARCHAR NOT NULL, 
	runner VARCHAR, 
	data JSON NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE record_fetch_item (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	batch_id CHAR(32) NOT NULL, 
	site VARCHAR NOT NULL, 
	status VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE record_fetch_site (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	site VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_fetch_site_site UNIQUE (site)
);
CREATE TABLE record_host (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	name VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_host_name UNIQUE (name)
);
CREATE TABLE record_invite (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	workspace VARCHAR NOT NULL, 
	role VARCHAR NOT NULL, 
	email VARCHAR NOT NULL, 
	token_hash VARCHAR NOT NULL, 
	expires_at DATETIME NOT NULL, 
	created_by VARCHAR NOT NULL, 
	used_by VARCHAR, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_invite_token_hash UNIQUE (token_hash)
);
CREATE TABLE record_lease (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	name VARCHAR NOT NULL, 
	holder VARCHAR NOT NULL, 
	expires_at DATETIME NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_lease_name UNIQUE (name)
);
CREATE TABLE record_membership (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	user VARCHAR NOT NULL, 
	workspace VARCHAR NOT NULL, 
	role VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_membership_user_workspace UNIQUE (user, workspace)
);
CREATE TABLE record_oauth_client (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	client_id VARCHAR NOT NULL, 
	source VARCHAR NOT NULL, 
	approved BOOLEAN NOT NULL, 
	last_used_at DATETIME, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_oauth_client_client_id UNIQUE (client_id)
);
CREATE TABLE record_oauth_grant (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	user_id CHAR(32) NOT NULL, 
	client_id VARCHAR NOT NULL, 
	workspace VARCHAR NOT NULL, 
	family_hash VARCHAR NOT NULL, 
	access_hash VARCHAR NOT NULL, 
	refresh_hash VARCHAR NOT NULL, 
	access_expires_at DATETIME NOT NULL, 
	refresh_expires_at DATETIME NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_oauth_grant_family_hash UNIQUE (family_hash), 
	CONSTRAINT uq_record_oauth_grant_access_hash UNIQUE (access_hash), 
	CONSTRAINT uq_record_oauth_grant_refresh_hash UNIQUE (refresh_hash)
);
CREATE TABLE record_orch_action (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	project VARCHAR NOT NULL, 
	"key" VARCHAR NOT NULL, 
	state VARCHAR NOT NULL, 
	"when" VARCHAR NOT NULL, 
	assignee VARCHAR, 
	task VARCHAR, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_orch_action_project_key UNIQUE (project, "key")
);
CREATE TABLE record_orch_agent (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	name VARCHAR NOT NULL, 
	role VARCHAR NOT NULL, 
	manager VARCHAR, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_orch_agent_name UNIQUE (name)
);
CREATE TABLE record_orch_agent_session (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	agent VARCHAR NOT NULL, 
	task VARCHAR NOT NULL, 
	state VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE record_orch_agent_token (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	agent VARCHAR NOT NULL, 
	hash VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_orch_agent_token_hash UNIQUE (hash)
);
CREATE TABLE record_orch_chat (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	owner VARCHAR NOT NULL, 
	state VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE record_orch_chat_permission (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	chat CHAR(32) NOT NULL, 
	state VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE record_orch_chat_token (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	chat CHAR(32) NOT NULL, 
	hash VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_orch_chat_token_hash UNIQUE (hash)
);
CREATE TABLE record_orch_counter (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	project VARCHAR NOT NULL, 
	prefix VARCHAR NOT NULL, 
	last BIGINT NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_orch_counter_project_prefix_last UNIQUE (project, prefix, last)
);
CREATE TABLE record_orch_feature (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	project VARCHAR NOT NULL, 
	"key" VARCHAR NOT NULL, 
	"order" BIGINT NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_orch_feature_project_key UNIQUE (project, "key")
);
CREATE TABLE record_orch_host_issue (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	host VARCHAR NOT NULL, 
	issue VARCHAR NOT NULL, 
	closed_at DATETIME, 
	action VARCHAR, 
	data JSON NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE record_orch_link (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	project VARCHAR NOT NULL, 
	owner_kind VARCHAR NOT NULL, 
	owner VARCHAR NOT NULL, 
	url VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_orch_link_project_owner_kind_owner_url UNIQUE (project, owner_kind, owner, url)
);
CREATE TABLE record_orch_message (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	question CHAR(32) NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE record_orch_note (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	owner_kind VARCHAR NOT NULL, 
	owner CHAR(32) NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE record_orch_project (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	name VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_orch_project_name UNIQUE (name)
);
CREATE TABLE record_orch_project_member (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	project VARCHAR NOT NULL, 
	user VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_orch_project_member_project_user UNIQUE (project, user)
);
CREATE TABLE record_orch_question (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	project VARCHAR NOT NULL, 
	"key" VARCHAR NOT NULL, 
	state VARCHAR NOT NULL, 
	"to" VARCHAR NOT NULL, 
	task VARCHAR, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_orch_question_project_key UNIQUE (project, "key")
);
CREATE TABLE record_orch_repo (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	project VARCHAR NOT NULL, 
	name VARCHAR NOT NULL, 
	github VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_orch_repo_project_name UNIQUE (project, name)
);
CREATE TABLE record_orch_review (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	project VARCHAR NOT NULL, 
	task VARCHAR NOT NULL, 
	head VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE record_orch_session_event (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	agent VARCHAR NOT NULL, 
	session CHAR(32) NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE record_orch_state_change (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	task CHAR(32) NOT NULL, 
	at DATETIME NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE record_orch_task (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	project VARCHAR NOT NULL, 
	feature VARCHAR NOT NULL, 
	"key" VARCHAR NOT NULL, 
	assignee VARCHAR, 
	position BIGINT, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_orch_task_project_key UNIQUE (project, "key")
);
CREATE TABLE record_orch_usage_alert (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	agent VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_orch_usage_alert_agent UNIQUE (agent)
);
CREATE TABLE record_orch_wait (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	task CHAR(32) NOT NULL, 
	start DATETIME NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE record_passkey_credential (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	user VARCHAR NOT NULL, 
	user_id CHAR(32) NOT NULL, 
	rp_id VARCHAR NOT NULL, 
	credential_id VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_passkey_credential_credential_id UNIQUE (credential_id)
);
CREATE TABLE record_password_credential (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	user VARCHAR NOT NULL, 
	user_id CHAR(32) NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_password_credential_user_id UNIQUE (user_id)
);
CREATE TABLE record_person_session (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	user VARCHAR NOT NULL, 
	user_id CHAR(32) NOT NULL, 
	token_hash VARCHAR NOT NULL, 
	expires_at DATETIME NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_person_session_token_hash UNIQUE (token_hash)
);
CREATE TABLE record_plugin_settings (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	plugin VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_plugin_settings_plugin UNIQUE (plugin)
);
CREATE TABLE record_plugin_state (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	plugin VARCHAR NOT NULL, 
	account_id CHAR(32) NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_plugin_state_plugin_account_id UNIQUE (plugin, account_id)
);
CREATE TABLE record_remote_hub (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	name VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_remote_hub_name UNIQUE (name)
);
CREATE TABLE record_run (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	action_id CHAR(32) NOT NULL, 
	action VARCHAR NOT NULL, 
	event_id CHAR(32), 
	subscription_id CHAR(32), 
	subscription VARCHAR, 
	status VARCHAR NOT NULL, 
	dispatch CHAR(32), 
	runner VARCHAR, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_run_event_id_action_id_subscription_id_dispatch UNIQUE (event_id, action_id, subscription_id, dispatch)
);
CREATE TABLE record_schedule (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	name VARCHAR NOT NULL, 
	enabled BOOLEAN NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_schedule_name UNIQUE (name)
);
CREATE TABLE record_subscription (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	name VARCHAR NOT NULL, 
	enabled BOOLEAN NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_subscription_name UNIQUE (name)
);
CREATE TABLE record_totp_credential (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	user VARCHAR NOT NULL, 
	user_id CHAR(32) NOT NULL, 
	confirmed BOOLEAN NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_totp_credential_user_id UNIQUE (user_id)
);
CREATE TABLE record_user (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	handle VARCHAR NOT NULL, 
	email VARCHAR, 
	status VARCHAR NOT NULL, 
	default_workspace VARCHAR, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_user_handle UNIQUE (handle), 
	CONSTRAINT uq_record_user_email UNIQUE (email)
);
CREATE TABLE record_web_pairing (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	hash VARCHAR NOT NULL, 
	expires_at DATETIME NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_web_pairing_hash UNIQUE (hash)
);
CREATE TABLE record_web_session (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	hash VARCHAR NOT NULL, 
	expires_at DATETIME NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_web_session_hash UNIQUE (hash)
);
CREATE TABLE record_workspace (
	id CHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	name VARCHAR NOT NULL, 
	status VARCHAR NOT NULL, 
	data JSON NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_record_workspace_name UNIQUE (name)
);
CREATE TABLE schema_version (
	id INTEGER NOT NULL, 
	version INTEGER NOT NULL, 
	PRIMARY KEY (id)
);
INSERT INTO "schema_version" VALUES(1,3);
CREATE TABLE site (
	id CHAR(32) NOT NULL, 
	"key" VARCHAR NOT NULL, 
	name VARCHAR, 
	default_output_dir VARCHAR, 
	notes VARCHAR, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE ("key")
);
CREATE TABLE strategy (
	id CHAR(32) NOT NULL, 
	site_key VARCHAR NOT NULL, 
	url_pattern VARCHAR, 
	tool VARCHAR NOT NULL, 
	options JSON NOT NULL, 
	chain JSON, 
	requires_auth BOOLEAN NOT NULL, 
	source VARCHAR NOT NULL, 
	priority INTEGER NOT NULL, 
	success_count INTEGER NOT NULL, 
	failure_count INTEGER NOT NULL, 
	consecutive_failures INTEGER NOT NULL, 
	last_success_at DATETIME, 
	last_error JSON, 
	enabled BOOLEAN NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(site_key) REFERENCES site ("key")
);
CREATE INDEX ix_download_record_started_at ON download_record (started_at);
CREATE INDEX ix_download_record_site_key ON download_record (site_key);
CREATE INDEX ix_strategy_site_key ON strategy (site_key);
CREATE INDEX ix_record_access_token_created_at ON record_access_token (created_at);
CREATE INDEX ix_record_access_token_prefix ON record_access_token (prefix);
CREATE INDEX ix_record_access_token_user ON record_access_token (user);
CREATE INDEX ix_record_access_token_user_id ON record_access_token (user_id);
CREATE INDEX ix_record_access_token_hash ON record_access_token (hash);
CREATE INDEX ix_record_account_enabled ON record_account (enabled);
CREATE INDEX ix_record_account_name ON record_account (name);
CREATE INDEX ix_record_account_created_at ON record_account (created_at);
CREATE INDEX ix_record_account_status ON record_account (status);
CREATE INDEX ix_record_account_integration ON record_account (integration);
CREATE INDEX ix_record_action_plugin ON record_action (plugin);
CREATE INDEX ix_record_action_enabled ON record_action (enabled);
CREATE INDEX ix_record_action_created_at ON record_action (created_at);
CREATE INDEX ix_record_action_name ON record_action (name);
CREATE INDEX ix_record_ai_provider_name ON record_ai_provider (name);
CREATE INDEX ix_record_ai_provider_plugin ON record_ai_provider (plugin);
CREATE INDEX ix_record_ai_provider_enabled ON record_ai_provider (enabled);
CREATE INDEX ix_record_ai_provider_created_at ON record_ai_provider (created_at);
CREATE INDEX ix_record_event_type ON record_event (type);
CREATE INDEX ix_record_event_status ON record_event (status);
CREATE INDEX ix_record_event_source ON record_event (source);
CREATE INDEX ix_record_event_dedupe_key ON record_event (dedupe_key);
CREATE INDEX ix_record_event_created_at ON record_event (created_at);
CREATE INDEX ix_record_event_account_id ON record_event (account_id);
CREATE INDEX ix_record_event_caused_by ON record_event (caused_by);
CREATE INDEX ix_record_fetch_batch_status ON record_fetch_batch (status);
CREATE INDEX ix_record_fetch_batch_created_at ON record_fetch_batch (created_at);
CREATE INDEX ix_record_fetch_batch_runner ON record_fetch_batch (runner);
CREATE INDEX ix_record_fetch_item_batch_id ON record_fetch_item (batch_id);
CREATE INDEX ix_record_fetch_item_site ON record_fetch_item (site);
CREATE INDEX ix_record_fetch_item_created_at ON record_fetch_item (created_at);
CREATE INDEX ix_record_fetch_item_status ON record_fetch_item (status);
CREATE INDEX ix_record_fetch_site_created_at ON record_fetch_site (created_at);
CREATE INDEX ix_record_fetch_site_site ON record_fetch_site (site);
CREATE INDEX ix_record_host_created_at ON record_host (created_at);
CREATE INDEX ix_record_host_name ON record_host (name);
CREATE INDEX ix_record_invite_workspace ON record_invite (workspace);
CREATE INDEX ix_record_invite_email ON record_invite (email);
CREATE INDEX ix_record_invite_created_by ON record_invite (created_by);
CREATE INDEX ix_record_invite_created_at ON record_invite (created_at);
CREATE INDEX ix_record_invite_token_hash ON record_invite (token_hash);
CREATE INDEX ix_record_invite_used_by ON record_invite (used_by);
CREATE INDEX ix_record_invite_role ON record_invite (role);
CREATE INDEX ix_record_invite_expires_at ON record_invite (expires_at);
CREATE INDEX ix_record_lease_holder ON record_lease (holder);
CREATE INDEX ix_record_lease_created_at ON record_lease (created_at);
CREATE INDEX ix_record_lease_expires_at ON record_lease (expires_at);
CREATE INDEX ix_record_lease_name ON record_lease (name);
CREATE INDEX ix_record_membership_workspace ON record_membership (workspace);
CREATE INDEX ix_record_membership_role ON record_membership (role);
CREATE INDEX ix_record_membership_user ON record_membership (user);
CREATE INDEX ix_record_membership_created_at ON record_membership (created_at);
CREATE INDEX ix_record_oauth_client_source ON record_oauth_client (source);
CREATE INDEX ix_record_oauth_client_last_used_at ON record_oauth_client (last_used_at);
CREATE INDEX ix_record_oauth_client_created_at ON record_oauth_client (created_at);
CREATE INDEX ix_record_oauth_client_client_id ON record_oauth_client (client_id);
CREATE INDEX ix_record_oauth_client_approved ON record_oauth_client (approved);
CREATE INDEX ix_record_oauth_grant_user_id ON record_oauth_grant (user_id);
CREATE INDEX ix_record_oauth_grant_family_hash ON record_oauth_grant (family_hash);
CREATE INDEX ix_record_oauth_grant_access_expires_at ON record_oauth_grant (access_expires_at);
CREATE INDEX ix_record_oauth_grant_client_id ON record_oauth_grant (client_id);
CREATE INDEX ix_record_oauth_grant_access_hash ON record_oauth_grant (access_hash);
CREATE INDEX ix_record_oauth_grant_refresh_expires_at ON record_oauth_grant (refresh_expires_at);
CREATE INDEX ix_record_oauth_grant_created_at ON record_oauth_grant (created_at);
CREATE INDEX ix_record_oauth_grant_workspace ON record_oauth_grant (workspace);
CREATE INDEX ix_record_oauth_grant_refresh_hash ON record_oauth_grant (refresh_hash);
CREATE INDEX ix_record_orch_action_state ON record_orch_action (state);
CREATE INDEX ix_record_orch_action_task ON record_orch_action (task);
CREATE INDEX ix_record_orch_action_project ON record_orch_action (project);
CREATE INDEX ix_record_orch_action_when ON record_orch_action ("when");
CREATE INDEX ix_record_orch_action_key ON record_orch_action ("key");
CREATE INDEX ix_record_orch_action_assignee ON record_orch_action (assignee);
CREATE INDEX ix_record_orch_action_created_at ON record_orch_action (created_at);
CREATE INDEX ix_record_orch_agent_created_at ON record_orch_agent (created_at);
CREATE INDEX ix_record_orch_agent_manager ON record_orch_agent (manager);
CREATE INDEX ix_record_orch_agent_name ON record_orch_agent (name);
CREATE INDEX ix_record_orch_agent_role ON record_orch_agent (role);
CREATE INDEX ix_record_orch_agent_session_task ON record_orch_agent_session (task);
CREATE INDEX ix_record_orch_agent_session_agent ON record_orch_agent_session (agent);
CREATE INDEX ix_record_orch_agent_session_state ON record_orch_agent_session (state);
CREATE INDEX ix_record_orch_agent_session_created_at ON record_orch_agent_session (created_at);
CREATE INDEX ix_record_orch_agent_token_agent ON record_orch_agent_token (agent);
CREATE INDEX ix_record_orch_agent_token_created_at ON record_orch_agent_token (created_at);
CREATE INDEX ix_record_orch_agent_token_hash ON record_orch_agent_token (hash);
CREATE INDEX ix_record_orch_chat_state ON record_orch_chat (state);
CREATE INDEX ix_record_orch_chat_created_at ON record_orch_chat (created_at);
CREATE INDEX ix_record_orch_chat_owner ON record_orch_chat (owner);
CREATE INDEX ix_record_orch_chat_permission_state ON record_orch_chat_permission (state);
CREATE INDEX ix_record_orch_chat_permission_chat ON record_orch_chat_permission (chat);
CREATE INDEX ix_record_orch_chat_permission_created_at ON record_orch_chat_permission (created_at);
CREATE INDEX ix_record_orch_chat_token_hash ON record_orch_chat_token (hash);
CREATE INDEX ix_record_orch_chat_token_chat ON record_orch_chat_token (chat);
CREATE INDEX ix_record_orch_chat_token_created_at ON record_orch_chat_token (created_at);
CREATE INDEX ix_record_orch_counter_prefix ON record_orch_counter (prefix);
CREATE INDEX ix_record_orch_counter_project ON record_orch_counter (project);
CREATE INDEX ix_record_orch_counter_last ON record_orch_counter (last);
CREATE INDEX ix_record_orch_counter_created_at ON record_orch_counter (created_at);
CREATE INDEX ix_record_orch_feature_key ON record_orch_feature ("key");
CREATE INDEX ix_record_orch_feature_order ON record_orch_feature ("order");
CREATE INDEX ix_record_orch_feature_project ON record_orch_feature (project);
CREATE INDEX ix_record_orch_feature_created_at ON record_orch_feature (created_at);
CREATE INDEX ix_record_orch_host_issue_issue ON record_orch_host_issue (issue);
CREATE INDEX ix_record_orch_host_issue_closed_at ON record_orch_host_issue (closed_at);
CREATE INDEX ix_record_orch_host_issue_host ON record_orch_host_issue (host);
CREATE INDEX ix_record_orch_host_issue_action ON record_orch_host_issue (action);
CREATE INDEX ix_record_orch_host_issue_created_at ON record_orch_host_issue (created_at);
CREATE INDEX ix_record_orch_link_created_at ON record_orch_link (created_at);
CREATE INDEX ix_record_orch_link_owner_kind ON record_orch_link (owner_kind);
CREATE INDEX ix_record_orch_link_owner ON record_orch_link (owner);
CREATE INDEX ix_record_orch_link_project ON record_orch_link (project);
CREATE INDEX ix_record_orch_link_url ON record_orch_link (url);
CREATE INDEX ix_record_orch_message_question ON record_orch_message (question);
CREATE INDEX ix_record_orch_message_created_at ON record_orch_message (created_at);
CREATE INDEX ix_record_orch_note_owner_kind ON record_orch_note (owner_kind);
CREATE INDEX ix_record_orch_note_owner ON record_orch_note (owner);
CREATE INDEX ix_record_orch_note_created_at ON record_orch_note (created_at);
CREATE INDEX ix_record_orch_project_name ON record_orch_project (name);
CREATE INDEX ix_record_orch_project_created_at ON record_orch_project (created_at);
CREATE INDEX ix_record_orch_project_member_user ON record_orch_project_member (user);
CREATE INDEX ix_record_orch_project_member_created_at ON record_orch_project_member (created_at);
CREATE INDEX ix_record_orch_project_member_project ON record_orch_project_member (project);
CREATE INDEX ix_record_orch_question_to ON record_orch_question ("to");
CREATE INDEX ix_record_orch_question_created_at ON record_orch_question (created_at);
CREATE INDEX ix_record_orch_question_key ON record_orch_question ("key");
CREATE INDEX ix_record_orch_question_task ON record_orch_question (task);
CREATE INDEX ix_record_orch_question_project ON record_orch_question (project);
CREATE INDEX ix_record_orch_question_state ON record_orch_question (state);
CREATE INDEX ix_record_orch_repo_created_at ON record_orch_repo (created_at);
CREATE INDEX ix_record_orch_repo_github ON record_orch_repo (github);
CREATE INDEX ix_record_orch_repo_project ON record_orch_repo (project);
CREATE INDEX ix_record_orch_repo_name ON record_orch_repo (name);
CREATE INDEX ix_record_orch_review_created_at ON record_orch_review (created_at);
CREATE INDEX ix_record_orch_review_project ON record_orch_review (project);
CREATE INDEX ix_record_orch_review_task ON record_orch_review (task);
CREATE INDEX ix_record_orch_review_head ON record_orch_review (head);
CREATE INDEX ix_record_orch_session_event_session ON record_orch_session_event (session);
CREATE INDEX ix_record_orch_session_event_created_at ON record_orch_session_event (created_at);
CREATE INDEX ix_record_orch_session_event_agent ON record_orch_session_event (agent);
CREATE INDEX ix_record_orch_state_change_at ON record_orch_state_change (at);
CREATE INDEX ix_record_orch_state_change_task ON record_orch_state_change (task);
CREATE INDEX ix_record_orch_state_change_created_at ON record_orch_state_change (created_at);
CREATE INDEX ix_record_orch_task_created_at ON record_orch_task (created_at);
CREATE INDEX ix_record_orch_task_assignee ON record_orch_task (assignee);
CREATE INDEX ix_record_orch_task_feature ON record_orch_task (feature);
CREATE INDEX ix_record_orch_task_position ON record_orch_task (position);
CREATE INDEX ix_record_orch_task_project ON record_orch_task (project);
CREATE INDEX ix_record_orch_task_key ON record_orch_task ("key");
CREATE INDEX ix_record_orch_usage_alert_created_at ON record_orch_usage_alert (created_at);
CREATE INDEX ix_record_orch_usage_alert_agent ON record_orch_usage_alert (agent);
CREATE INDEX ix_record_orch_wait_start ON record_orch_wait (start);
CREATE INDEX ix_record_orch_wait_task ON record_orch_wait (task);
CREATE INDEX ix_record_orch_wait_created_at ON record_orch_wait (created_at);
CREATE INDEX ix_record_passkey_credential_created_at ON record_passkey_credential (created_at);
CREATE INDEX ix_record_passkey_credential_credential_id ON record_passkey_credential (credential_id);
CREATE INDEX ix_record_passkey_credential_user_id ON record_passkey_credential (user_id);
CREATE INDEX ix_record_passkey_credential_user ON record_passkey_credential (user);
CREATE INDEX ix_record_passkey_credential_rp_id ON record_passkey_credential (rp_id);
CREATE INDEX ix_record_password_credential_user_id ON record_password_credential (user_id);
CREATE INDEX ix_record_password_credential_created_at ON record_password_credential (created_at);
CREATE INDEX ix_record_password_credential_user ON record_password_credential (user);
CREATE INDEX ix_record_person_session_expires_at ON record_person_session (expires_at);
CREATE INDEX ix_record_person_session_created_at ON record_person_session (created_at);
CREATE INDEX ix_record_person_session_user_id ON record_person_session (user_id);
CREATE INDEX ix_record_person_session_user ON record_person_session (user);
CREATE INDEX ix_record_person_session_token_hash ON record_person_session (token_hash);
CREATE INDEX ix_record_plugin_settings_plugin ON record_plugin_settings (plugin);
CREATE INDEX ix_record_plugin_settings_created_at ON record_plugin_settings (created_at);
CREATE INDEX ix_record_plugin_state_account_id ON record_plugin_state (account_id);
CREATE INDEX ix_record_plugin_state_plugin ON record_plugin_state (plugin);
CREATE INDEX ix_record_plugin_state_created_at ON record_plugin_state (created_at);
CREATE INDEX ix_record_remote_hub_created_at ON record_remote_hub (created_at);
CREATE INDEX ix_record_remote_hub_name ON record_remote_hub (name);
CREATE INDEX ix_record_run_action_id ON record_run (action_id);
CREATE INDEX ix_record_run_subscription ON record_run (subscription);
CREATE INDEX ix_record_run_runner ON record_run (runner);
CREATE INDEX ix_record_run_created_at ON record_run (created_at);
CREATE INDEX ix_record_run_event_id ON record_run (event_id);
CREATE INDEX ix_record_run_status ON record_run (status);
CREATE INDEX ix_record_run_action ON record_run (action);
CREATE INDEX ix_record_run_subscription_id ON record_run (subscription_id);
CREATE INDEX ix_record_run_dispatch ON record_run (dispatch);
CREATE INDEX ix_record_schedule_name ON record_schedule (name);
CREATE INDEX ix_record_schedule_enabled ON record_schedule (enabled);
CREATE INDEX ix_record_schedule_created_at ON record_schedule (created_at);
CREATE INDEX ix_record_subscription_created_at ON record_subscription (created_at);
CREATE INDEX ix_record_subscription_name ON record_subscription (name);
CREATE INDEX ix_record_subscription_enabled ON record_subscription (enabled);
CREATE INDEX ix_record_totp_credential_confirmed ON record_totp_credential (confirmed);
CREATE INDEX ix_record_totp_credential_user_id ON record_totp_credential (user_id);
CREATE INDEX ix_record_totp_credential_user ON record_totp_credential (user);
CREATE INDEX ix_record_totp_credential_created_at ON record_totp_credential (created_at);
CREATE INDEX ix_record_user_status ON record_user (status);
CREATE INDEX ix_record_user_created_at ON record_user (created_at);
CREATE INDEX ix_record_user_handle ON record_user (handle);
CREATE INDEX ix_record_user_default_workspace ON record_user (default_workspace);
CREATE INDEX ix_record_user_email ON record_user (email);
CREATE INDEX ix_record_web_pairing_hash ON record_web_pairing (hash);
CREATE INDEX ix_record_web_pairing_expires_at ON record_web_pairing (expires_at);
CREATE INDEX ix_record_web_pairing_created_at ON record_web_pairing (created_at);
CREATE INDEX ix_record_web_session_created_at ON record_web_session (created_at);
CREATE INDEX ix_record_web_session_expires_at ON record_web_session (expires_at);
CREATE INDEX ix_record_web_session_hash ON record_web_session (hash);
CREATE INDEX ix_record_workspace_name ON record_workspace (name);
CREATE INDEX ix_record_workspace_created_at ON record_workspace (created_at);
CREATE INDEX ix_record_workspace_status ON record_workspace (status);
COMMIT;
