//! Loopback-only, single-user console. The initial URL is consumed on exchange.

use std::fs;
use std::io::{self, Cursor, Read, Write};
use std::path::Path;

use scar_core::redact::redact;
use scar_core::schema::{Gate, Playbook};
use scar_core::sha256_hex;
use scar_store::trust::{document_items, PolicyFiles, Scope, TrustStatus};
use scar_store::Store;
use serde::Deserialize;
use serde_json::{json, Value};
use tempfile::NamedTempFile;
use tiny_http::{Header, Method, Request, Response, Server};

use crate::{combined, feedback, open_store, policy_files, state_json, Label, Result};

const HTML: &str = include_str!("ui_assets/index.html");
const _: () = assert!(HTML.len() < 12_000);
const MAX_BODY: u64 = 1_048_576;
type Reply = Response<Cursor<Vec<u8>>>;

fn token() -> Result<String> {
    let mut bytes = [0; 32];
    getrandom::fill(&mut bytes)?;
    Ok(sha256_hex(&bytes))
}

fn header(name: &str, value: &str) -> Header {
    Header::from_bytes(name.as_bytes(), value.as_bytes()).expect("ASCII response header")
}

fn field<'a>(request: &'a Request, name: &'static str) -> Option<&'a str> {
    request
        .headers()
        .iter()
        .find(|h| h.field.equiv(name))
        .map(|h| h.value.as_str())
}

fn response(status: u16, body: Value) -> Reply {
    Response::from_data(body.to_string())
        .with_status_code(status)
        .with_header(header("Content-Type", "application/json; charset=utf-8"))
}

struct Console<'a> {
    state: &'a Path,
    project: Option<&'a Path>,
    store: Store,
    host: String,
    startup: Option<String>,
    cookie: String,
    csrf: String,
}

impl Console<'_> {
    fn route(&mut self, req: &mut Request, nonce: &str) -> Result<Reply> {
        if field(req, "Host") != Some(&self.host)
            || field(req, "Origin").is_some_and(|o| o != format!("http://{}", self.host))
        {
            return Ok(response(403, json!({"error":"Invalid origin"})));
        }
        if let Some(code) = req.url().strip_prefix("/?token=") {
            if req.method() != &Method::Get || self.startup.as_deref() != Some(code) {
                return Ok(response(403, json!({"error":"Expired or invalid URL"})));
            }
            self.startup = None;
            return Ok(response(303, json!({}))
                .with_header(header("Location", "/"))
                .with_header(header(
                    "Set-Cookie",
                    &format!("{}; Path=/; HttpOnly; SameSite=Strict", self.cookie),
                )));
        }
        if !field(req, "Cookie")
            .is_some_and(|s| s.split(';').any(|item| item.trim() == self.cookie))
        {
            return Ok(response(
                401,
                json!({"error":"Open the one-time URL printed by scar ui"}),
            ));
        }
        match (req.method(), req.url()) {
            (&Method::Get, "/") => Ok(Response::from_data(HTML.replace("__NONCE__", nonce))
                .with_header(header("Content-Type", "text/html; charset=utf-8"))),
            (&Method::Get, "/api/state") => {
                let mut data = state_json(self.state, self.project, &self.store)?;
                data["csrf_token"] = json!(self.csrf);
                Ok(response(200, data))
            }
            (&Method::Post, _) => {
                if field(req, "X-CSRF-Token") != Some(&self.csrf) {
                    return Ok(response(403, json!({"error":"Invalid CSRF token"})));
                }
                if !field(req, "Content-Type")
                    .is_some_and(|s| s.split(';').next() == Some("application/json"))
                {
                    return Ok(response(415, json!({"error":"Expected application/json"})));
                }
                let mut bytes = Vec::new();
                req.as_reader().take(MAX_BODY + 1).read_to_end(&mut bytes)?;
                if bytes.len() as u64 > MAX_BODY {
                    return Ok(response(413, json!({"error":"Request too large"})));
                }
                let data = match req.url() {
                    "/api/pause" => {
                        let input: Pause = serde_json::from_slice(&bytes)?;
                        self.store.set_paused(input.paused)?;
                        json!({"paused":input.paused})
                    }
                    "/api/feedback" => {
                        let f: Feedback = serde_json::from_slice(&bytes)?;
                        feedback(&self.store, f.intervention_id, f.label, f.note.as_deref())?
                    }
                    "/api/gate" | "/api/playbook" => {
                        self.edit(req.url() == "/api/gate", serde_json::from_slice(&bytes)?)?
                    }
                    _ => return Ok(response(404, json!({"error":"Unknown endpoint"}))),
                };
                Ok(response(200, data))
            }
            _ => Ok(response(404, json!({"error":"Unknown endpoint"}))),
        }
    }

    fn edit(&self, gate: bool, change: Change) -> Result<Value> {
        let (mut global, mut local) = policy_files(self.state, self.project)?;
        let project = if change.scope == Scope::Project {
            let root = self
                .project
                .ok_or("Start scar ui with --project to edit project rules")?;
            let trust = local.trust_status(&self.store, root)?;
            if !(trust == TrustStatus::Trusted
                || (trust == TrustStatus::Untrusted && local.0.is_empty()))
            {
                return Err(
                    "Review external project changes and run scar trust before editing".into(),
                );
            }
            Some(root)
        } else {
            None
        };
        let dir = project.map_or_else(|| self.state.to_owned(), |root| root.join(".scargate"));
        let files = if project.is_some() {
            &mut local
        } else {
            &mut global
        };
        let (name, next) = change.prepare(gate, files)?;
        let old = files.0.remove(&name);
        if let Some(bytes) = &next {
            files.0.insert(name.clone(), bytes.clone());
        }
        combined(&global, &local)?;
        let path = dir.join(&name);
        // Refuse to overwrite an external edit made since reading the source.
        let current = PolicyFiles::read(&dir)?;
        if current.0.get(&name) != old.as_ref() {
            return Err("File changed. Refresh and retry.".into());
        }
        publish(&path, next.as_deref(), old.is_none())?;
        if let Some(root) = project {
            if let Err(err) = local.approve(&self.store, root) {
                // Do not roll back over another writer's replacement.
                if PolicyFiles::read(&dir)?.0.get(&name) == next.as_ref() {
                    publish(&path, old.as_deref(), next.is_none())?;
                }
                return Err(err.into());
            }
        }
        Ok(json!({"ok":true,"scope":change.scope,"retrusted":project.is_some()}))
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Pause {
    paused: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Feedback {
    intervention_id: i64,
    label: Label,
    note: Option<String>,
}

#[derive(Default, Deserialize, PartialEq)]
#[serde(rename_all = "snake_case")]
enum Edit {
    Create,
    Update,
    Delete,
    #[default]
    Upsert,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Change {
    scope: Scope,
    #[serde(default)]
    action: Edit,
    id: Option<String>,
    gate: Option<Value>,
    playbook: Option<Value>,
    expected_sha256: Option<String>,
}

impl Change {
    fn prepare(&self, gate: bool, files: &PolicyFiles) -> Result<(String, Option<Vec<u8>>)> {
        let (category, object) = if gate {
            ("gates", &self.gate)
        } else {
            ("playbooks", &self.playbook)
        };
        let item_id = object.as_ref().and_then(|v| v["id"].as_str());
        let id = self.id.as_deref().or(item_id).ok_or("Missing policy id")?;
        if self.action != Edit::Delete && item_id != Some(id) {
            return Err("The object ID must match the requested ID".into());
        }
        let mut found = None;
        for (name, bytes) in &files.0 {
            if !name.starts_with(&format!("{category}/")) {
                continue;
            }
            let items = document_items(name, bytes)?;
            if let Some(i) = items.iter().position(|v| v["id"] == id) {
                if found.is_some() {
                    return Err("Duplicate policy ID".into());
                }
                found = Some((name.clone(), items, i));
            }
        }
        let (name, mut items, index) = match found {
            Some(_) if self.action == Edit::Create => return Err("That ID already exists".into()),
            Some((name, items, i)) => {
                if let Some(expected) = &self.expected_sha256 {
                    let actual = if gate {
                        serde_json::from_value::<Gate>(items[i].clone())?.snapshot_sha256()
                    } else {
                        serde_json::from_value::<Playbook>(items[i].clone())?.snapshot_sha256()
                    };
                    if *expected != actual {
                        return Err("Policy changed on disk. Refresh before editing.".into());
                    }
                }
                (name, items, i)
            }
            None if matches!(self.action, Edit::Update | Edit::Delete) => {
                return Err("Unknown policy ID".into())
            }
            None => {
                if id.is_empty()
                    || !id
                        .bytes()
                        .all(|b| b.is_ascii_alphanumeric() || b"_-.".contains(&b))
                    || id.starts_with('.')
                {
                    return Err(
                        "Use letters, digits, dots, underscores and hyphens for new IDs".into(),
                    );
                }
                let name = format!("{category}/{id}.json");
                if files.0.contains_key(&name) {
                    return Err("A different policy already uses that filename".into());
                }
                (name, Vec::new(), 0)
            }
        };
        if self.action == Edit::Delete {
            items.remove(index);
        } else {
            let value = object.clone().ok_or("Missing policy object")?;
            if items.is_empty() {
                items.push(value);
            } else {
                items[index] = value;
            }
        }
        if items.is_empty() {
            return Ok((name, None));
        }
        let mut doc = if items.len() == 1 {
            items.pop().unwrap()
        } else {
            json!({(category):items})
        };
        let bytes = if name.ends_with(".toml") {
            omit_nulls(&mut doc);
            toml::to_string_pretty(&doc)?.into_bytes()
        } else {
            serde_json::to_vec_pretty(&doc)?
        };
        Ok((name, Some(bytes)))
    }
}

fn omit_nulls(item: &mut Value) {
    match item {
        Value::Object(m) => {
            m.retain(|_, v| !v.is_null());
            m.values_mut().for_each(omit_nulls);
        }
        Value::Array(items) => items.iter_mut().for_each(omit_nulls),
        _ => {}
    }
}

fn publish(path: &Path, bytes: Option<&[u8]>, create: bool) -> Result<()> {
    let Some(bytes) = bytes else {
        return Ok(fs::remove_file(path)?);
    };
    let parent = path.parent().ok_or("Missing policy directory")?;
    fs::create_dir_all(parent)?;
    let mut tmp = NamedTempFile::new_in(parent)?;
    tmp.write_all(bytes)?;
    tmp.as_file().sync_all()?;
    if create {
        tmp.persist_noclobber(path)?;
    } else {
        tmp.persist(path)?;
    }
    Ok(())
}

pub fn serve(state: &Path, project: Option<&Path>, port: u16) -> Result<()> {
    let server = Server::http(("127.0.0.1", port))?;
    let addr = server.server_addr().to_ip().ok_or("missing TCP address")?;
    let startup = token()?;
    let mut ui = Console {
        state,
        project,
        store: open_store(state)?,
        host: addr.to_string(),
        startup: Some(startup.clone()),
        cookie: format!("scar_{}={}", addr.port(), token()?),
        csrf: token()?,
    };
    println!("http://{addr}/?token={startup}");
    io::stdout().flush()?;
    for mut req in server.incoming_requests() {
        let nonce = token()?;
        let policy=format!("default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'");
        let reply = ui
            .route(&mut req, &nonce)
            .unwrap_or_else(|error| response(400, json!({"error":redact(&error.to_string())})))
            .with_header(header("Content-Security-Policy", &policy))
            .with_header(header("X-Content-Type-Options", "nosniff"))
            .with_header(header("Cache-Control", "no-store"))
            .with_header(header("Referrer-Policy", "no-referrer"))
            .with_chunked_threshold(usize::MAX);
        if let Err(e) = req.respond(reply) {
            eprintln!("scar ui: {e}");
        }
    }
    Ok(())
}
