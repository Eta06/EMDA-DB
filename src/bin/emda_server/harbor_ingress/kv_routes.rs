//! Atomic ingress layout changes after authenticated shard readiness.

use super::{Admission, Admitted, CrlPolicy, ProjectConfig, Route, validate_id};
use crate::protocol::{self, Failure, Operation, Request};
use database_engine::kv_shard::KvShard;
use database_engine::remote::kv_shard_index;
use parking_lot::RwLock;
use rustix::fs::{Mode, OFlags, open};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::HashSet;
use std::fs::File;
use std::io::{self, Read, Write};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::sync::{Arc, mpsc};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};
use zeroize::Zeroizing;

type Error = Box<dyn std::error::Error>;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GroupConfig {
    pub id: String,
    pub max_in_flight: Option<usize>,
    active: PathBuf,
    candidate: PathBuf,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Manifest {
    generation: u64,
    layout: String,
    previous_layout: Option<String>,
    activation: Option<Activation>,
    shards: Vec<ShardConfig>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Activation {
    directory: PathBuf,
    id: String,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct ShardConfig {
    route: ProjectConfig,
    probe_credential: String,
    probe_token_file: PathBuf,
}

struct Layout {
    worker_crls: CrlPolicy,
    generation: u64,
    id: String,
    shards: Vec<(String, Arc<Route>)>,
}

pub struct Group {
    active: PathBuf,
    candidate: PathBuf,
    limit: usize,
    admission: Arc<Admission>,
    layout: RwLock<Layout>,
    _lock: File,
}

impl Group {
    pub fn open(config: &GroupConfig, limit: usize) -> Result<Self, Error> {
        let active_parent = config
            .active
            .parent()
            .ok_or("active route path requires a directory")?;
        if !config.active.is_absolute()
            || !config.candidate.is_absolute()
            || config.active == config.candidate
        {
            return Err("KV route manifests require distinct absolute paths".into());
        }
        crate::project::ensure_private_directory(active_parent)?;
        let mut path = config.active.as_os_str().to_owned();
        path.push(".lock");
        let lock = File::from(open(
            Path::new(&path),
            OFlags::CREATE | OFlags::RDWR | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
            Mode::RUSR | Mode::WUSR,
        )?);
        ensure_owned_file(&lock, 0o077)?;
        fs2::FileExt::try_lock_exclusive(&lock)?;
        let manifest = read_manifest(&config.active)?;
        let layout = Layout::open(&manifest, limit, CrlPolicy::Disabled)?;
        Ok(Self {
            active: config.active.clone(),
            candidate: config.candidate.clone(),
            limit,
            admission: Arc::new(Admission::new(limit)),
            layout: RwLock::new(layout),
            _lock: lock,
        })
    }

    pub fn admit(&self, mut request: Request) -> Result<Admitted, Failure> {
        let name = match &request.operation {
            Operation::KvGet { key }
            | Operation::KvPut { key, .. }
            | Operation::KvDelete { key } => key,
            _ => return Err(Failure::InvalidOperation),
        };
        let (route, project, layout_id) = {
            let layout = self.layout.read();
            if request
                .kv_layout
                .as_ref()
                .is_some_and(|id| *id != layout.id)
            {
                return Err(Failure::WrongShard);
            }
            let index =
                kv_shard_index(name, layout.shards.len() as u16).ok_or(Failure::InvalidRequest)?;
            let (project, route) = &layout.shards[usize::from(index)];
            (Arc::clone(route), project.clone(), layout.id.clone())
        };
        request.project = project;
        request.kv_layout = Some(layout_id);
        let body = serde_json::to_vec(&request).map_err(|_| Failure::InvalidRequest)?;
        if body.len() > protocol::MAX_FRAME {
            return Err(Failure::Limit);
        }
        let permit = self.admission.enter().ok_or(Failure::Busy)?;
        Ok(Admitted {
            route,
            body,
            permit,
        })
    }

    fn refresh(&self) -> Result<(), Error> {
        let manifest = read_manifest(&self.candidate)?;
        let require_crls = {
            let current = self.layout.read();
            if manifest.generation <= current.generation {
                return Ok(());
            }
            if current.generation.checked_add(1) != Some(manifest.generation)
                || manifest.previous_layout.as_deref() != Some(current.id.as_str())
                || manifest.layout == current.id
            {
                return Err("KV route change must advance the current layout exactly once".into());
            }
            current.worker_crls
        };
        let next = Layout::open(&manifest, self.limit, require_crls)?;
        next.probe(&manifest)?;
        let parent = self.active.parent().expect("validated active parent");
        let mut file = tempfile::NamedTempFile::new_in(parent)?;
        serde_json::to_writer(&mut file, &manifest)?;
        file.write_all(b"\n")?;
        file.as_file().sync_all()?;
        file.persist(&self.active)?;
        File::open(parent)?.sync_all()?;
        *self.layout.write() = next;
        eprintln!(
            "emda-server activated KV ingress layout {}",
            manifest.layout
        );
        Ok(())
    }
}

impl Layout {
    fn open(manifest: &Manifest, limit: usize, require_crls: CrlPolicy) -> Result<Self, Error> {
        let count = manifest.shards.len();
        let witness = KvShard {
            layout: manifest.layout.clone(),
            index: 0,
            count: count as u16,
        };
        if !(2..=256).contains(&count) || !witness.valid() {
            return Err("invalid KV ingress layout".into());
        }
        // A replacement can redistribute any key to any shard.
        let worker_crls = manifest.shards[0].route.crl_policy();
        if worker_crls < require_crls
            || manifest
                .shards
                .iter()
                .any(|s| s.route.crl_policy() != worker_crls)
        {
            return Err("KV layout cannot mix or remove worker CRL checks".into());
        }
        match (
            &manifest.activation,
            &manifest.previous_layout,
            manifest.generation,
        ) {
            (None, None, 0) => {}
            (Some(activation), Some(previous), generation)
                if generation > 0 && previous != &manifest.layout =>
            {
                activation.verify()?;
            }
            _ => {
                return Err("replacement KV layout requires a published activation receipt".into());
            }
        }
        let mut paths = HashSet::new();
        let mut shards = Vec::with_capacity(count);
        for shard in &manifest.shards {
            validate_id(&shard.route.id)?;
            validate_id(&shard.probe_credential)?;
            if !shard.probe_token_file.is_absolute() || !paths.insert(&shard.route.socket) {
                return Err("KV route needs a unique socket and absolute probe key path".into());
            }
            shards.push((
                shard.route.id.clone(),
                Arc::new(Route::open(&shard.route, limit)?),
            ));
        }
        Ok(Self {
            worker_crls,
            generation: manifest.generation,
            id: manifest.layout.clone(),
            shards,
        })
    }

    fn probe(&self, manifest: &Manifest) -> Result<(), Error> {
        let deadline = Instant::now() + Duration::from_secs(3);
        let count = self.shards.len() as u16;
        for (index, ((project, route), config)) in
            self.shards.iter().zip(&manifest.shards).enumerate()
        {
            let token = crate::encrypted_backup::load_key(&config.probe_token_file)?;
            let token = Zeroizing::new(protocol::hex(token.as_ref()));
            let request = |operation: Value, layout: Option<&str>| -> Result<Value, Error> {
                let body = Zeroizing::new(serde_json::to_vec(&json!({
                    "version": protocol::VERSION, "project": project, "credential": config.probe_credential,
                    "token": token.as_str(), "kv_layout": layout, "operation": operation,
                }))?);
                let result = route
                    .forward(&body, deadline)
                    .map_err(|_| "KV worker is unavailable")?;
                let value: Value = serde_json::from_slice(&result)?;
                if value["ok"] != true || value.get("result").is_none() {
                    return Err("KV worker rejected its readiness probe".into());
                }
                Ok(value)
            };
            let status = request(json!({"op":"project_status"}), None)?;
            let observed = &status["result"];
            if observed["kv_shard"] != json!({"layout":self.id, "index":index, "count":count})
                || observed["kv_write_state"] != "accepting"
            {
                return Err("KV worker did not confirm its replacement placement".into());
            }
            let name = (0..16_384)
                .map(|n| format!("emda-route-probe-{n}"))
                .find(|key| kv_shard_index(key, count) == Some(index as u16))
                .ok_or("could not select a bounded KV readiness key")?;
            request(json!({"op":"kv_get","key":name}), Some(&self.id))?;
        }
        Ok(())
    }
}

impl Activation {
    fn verify(&self) -> Result<(), Error> {
        if !self.directory.is_absolute() || self.id.len() != 64 {
            return Err("invalid KV activation identity".into());
        }
        crate::project::ensure_private_directory(&self.directory)?;
        let expected = protocol::from_hex(&self.id).ok_or("invalid KV activation receipt hex")?;
        let file = owned_file(&self.directory.join("reshard-cutover.receipt"), 0o022)?;
        let mut actual = Vec::new();
        file.take(33).read_to_end(&mut actual)?;
        if actual.len() != 32 || actual != expected {
            return Err("KV activation receipt does not match the candidate".into());
        }
        Ok(())
    }
}

fn owned_file(path: &Path, forbidden_mode: u32) -> io::Result<File> {
    let file = File::from(open(
        path,
        OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
        Mode::empty(),
    )?);
    ensure_owned_file(&file, forbidden_mode)?;
    Ok(file)
}

fn ensure_owned_file(file: &File, forbidden_mode: u32) -> io::Result<()> {
    let info = file.metadata()?;
    if !info.is_file()
        || info.nlink() != 1
        || info.uid() != rustix::process::geteuid().as_raw()
        || info.mode() & forbidden_mode != 0
    {
        return Err(io::Error::other("expected a private ingress layout file"));
    }
    Ok(())
}

fn read_manifest(path: &Path) -> Result<Manifest, Error> {
    crate::read_json(owned_file(path, 0o077)?)
}

pub struct Watcher {
    stop: mpsc::Sender<()>,
    join: Option<JoinHandle<()>>,
}

impl Watcher {
    pub fn start(groups: Vec<Arc<Group>>) -> io::Result<Option<Self>> {
        if groups.is_empty() {
            return Ok(None);
        }
        let (stop, wake) = mpsc::channel();
        let join = thread::Builder::new()
            .name("emda-ingress-layouts".into())
            .spawn(move || {
                while wake
                    .recv_timeout(Duration::from_secs(1))
                    .is_err_and(|error| error == mpsc::RecvTimeoutError::Timeout)
                {
                    for group in &groups {
                        let _ = group.refresh();
                        if !matches!(wake.try_recv(), Err(mpsc::TryRecvError::Empty)) {
                            return;
                        }
                    }
                }
            })?;
        Ok(Some(Self {
            stop,
            join: Some(join),
        }))
    }
}

impl Drop for Watcher {
    fn drop(&mut self) {
        let _ = self.stop.send(());
        if let Some(join) = self.join.take() {
            let _ = join.join();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn layout_cannot_disable_or_partially_apply_worker_crls() {
        let shard = json!({
            "route":{"id":"demo","socket":"/router","server_name":"localhost","ca_file":"/ca"},
            "probe_credential":"probe","probe_token_file":"/probe"
        });
        let mut manifest: Manifest = serde_json::from_value(json!({
            "generation":0, "layout":"demo", "shards":[shard, shard]
        }))
        .unwrap();
        let check = |manifest: &Manifest, required| {
            let error = Layout::open(manifest, 1, required).err().unwrap();
            assert_eq!(
                error.to_string(),
                "KV layout cannot mix or remove worker CRL checks"
            );
        };
        check(&manifest, CrlPolicy::Leaf);
        manifest.shards[1].route.worker_crl = Some("/list".into());
        check(&manifest, CrlPolicy::Disabled);
        manifest.shards.reverse();
        check(&manifest, CrlPolicy::Disabled);
        manifest.shards[1].route.worker_crl = Some("/list".into());
        check(&manifest, CrlPolicy::Chain);
        manifest.shards[1].route.worker_issuer_crl = Some("/root".into());
        check(&manifest, CrlPolicy::Leaf);
        manifest.shards.reverse();
        check(&manifest, CrlPolicy::Disabled);
    }
}
