//! Staging-to-game deploy, append, and rollback pipeline.
use super::*;

struct Planned {
    source: PathBuf,
    destination: PathBuf,
    relative: String,
    /// Hashed at preflight, not at apply time, so the work between the
    /// mutation-time `check_ancestors` re-check and the actual write in
    /// `place` stays as small as possible (narrows the TOCTOU window).
    source_hash: String,
    backup: Option<PathBuf>,
}

impl Service {
    pub fn deploy(&self, component: &str, name: Option<String>) -> Result<Manifest> {
        Ok(self.deploy_report(component, name)?.0)
    }

    /// Deploy `staging/<component>`; returns the saved manifest and ownership warnings.
    pub fn deploy_report(
        &self,
        component: &str,
        name: Option<String>,
    ) -> Result<(Manifest, Vec<String>)> {
        let id = component_id(component)?;
        // Read before `ensure_exclusive_game` may adopt it (see
        // `adopt_owner_record_if_unowned`) or before the first successful
        // save claims it below, so the migration-limit warning below can
        // tell "this call is the one establishing ownership" from "ownership
        // was already recorded". See docs/parity/deployment-csharp-audit.md
        // for why this stays a warning rather than a refusal.
        let record_existed = intake::optional_text(&owner_record_path(&self.game)?)?
            .is_some_and(|text| !text.trim().is_empty());
        self.ensure_exclusive_game()?;
        let staged = self.staged_directory(component, &id)?;
        ensure!(
            !self.manifest_path(&id).exists(),
            "Component {id} is already deployed. Uninstall it first so the files it displaced stay backed up."
        );
        let backup = self.backup(&id);
        let foreign = self.foreign_index(&id)?;
        let label = name.clone().unwrap_or_else(|| id.clone());
        let mut warnings = Vec::new();

        // Preflight the whole staged tree before the game directory changes.
        let mut plans = Vec::new();
        let mut seen = BTreeSet::new();
        for item in walkdir::WalkDir::new(&staged)
            .min_depth(1)
            .sort_by_file_name()
        {
            let item = item?;
            let kind = item.file_type();
            if kind.is_dir() {
                continue;
            }
            ensure!(
                !kind.is_symlink(),
                "Symlinks are unsupported in staged trees: {}",
                item.path().display()
            );
            ensure!(
                kind.is_file(),
                "Unsupported special file in staged tree: {}",
                item.path().display()
            );
            let raw = item
                .path()
                .strip_prefix(&staged)?
                .to_string_lossy()
                .replace('\\', "/");
            let (destination, relative) = resolve_case(&self.game, &relative_parts(&raw)?)?;
            ensure!(
                seen.insert(crate::unicode_case::ordinal_key(&relative)),
                "Staged files differ only by case and would both deploy to {relative}"
            );
            check_ancestors(&self.game, &relative)?;
            let backup_path = match fs::symlink_metadata(&destination) {
                Ok(meta) if meta.is_file() => {
                    let path = backup.join(relative_parts(&relative)?);
                    ensure!(
                        fs::symlink_metadata(&path).is_err(),
                        "An earlier backup for this component is still present at {}. Restore or remove it before deploying again.",
                        path.display()
                    );
                    Some(path)
                }
                Ok(_) => bail!(
                    "Deployment target is not a regular file: {}",
                    destination.display()
                ),
                Err(error) if error.kind() == ErrorKind::NotFound => None,
                Err(error) => return Err(error.into()),
            };
            if let Some((owner, _)) = foreign.get(&crate::unicode_case::ordinal_key(&relative)) {
                warnings.push(format!(
                    "Conflict: '{relative}' from component '{label}' is already deployed by component '{owner}'. The new file will overwrite it."
                ));
            }
            let source_hash = hash(item.path())?;
            plans.push(Planned {
                source: item.path().to_path_buf(),
                destination,
                relative,
                source_hash,
                backup: backup_path,
            });
        }

        if !record_existed {
            let overwritten = plans.iter().filter(|plan| plan.backup.is_some()).count();
            if overwritten > 0 {
                warnings.push(format!(
                    "Claiming ownership of {} for the first time while deploying {label}, and {overwritten} existing file(s) in its target paths will be backed up and overwritten; if another manager already tracks these files this could not be verified.",
                    self.game.display()
                ));
            }
        }

        let mut manifest = Manifest {
            component_guid: id.clone(),
            component_name: name,
            deployed_utc: Utc::now(),
            entries: Vec::new(),
        };
        let mut done: Vec<(&Planned, Entry)> = Vec::new();
        for plan in &plans {
            match self.apply(plan) {
                Ok(entry) => done.push((plan, entry)),
                Err(error) => {
                    let mut left = self.roll_back(&done, &backup);
                    left.extend(stranded(plan));
                    let empty = Manifest {
                        entries: Vec::new(),
                        ..manifest.clone()
                    };
                    return Err(self.abort(
                        empty,
                        left,
                        error,
                        &format!("Deploy of {label} failed at {}", plan.relative),
                    ));
                }
            }
        }
        manifest.entries = done.iter().map(|(_, entry)| entry.clone()).collect();
        if let Err(error) = self.save(&manifest) {
            let left = self.roll_back(&done, &backup);
            let empty = Manifest {
                entries: Vec::new(),
                ..manifest.clone()
            };
            return Err(self.abort(empty, left, error, "Deployment manifest could not be saved"));
        }
        Ok((manifest, warnings))
    }

    /// Finish a failed batch: report a clean rollback, or record what could not
    /// be returned in `base` so a later uninstall can finish the job.
    fn abort(
        &self,
        mut base: Manifest,
        left: Vec<Entry>,
        error: anyhow::Error,
        what: &str,
    ) -> anyhow::Error {
        if left.is_empty() {
            return error.context(format!("{what}; this batch was rolled back"));
        }
        let paths: Vec<String> = left
            .iter()
            .map(|entry| entry.relative_path.clone())
            .collect();
        base.entries.extend(left);
        let recorded = match self.save(&base) {
            Ok(()) => format!(
                "they are recorded in {} so uninstall can finish",
                self.manifest_path(&component_id(&base.component_guid).unwrap_or_default())
                    .display()
            ),
            Err(save) => format!("recording them also failed ({save})"),
        };
        error.context(format!(
            "{what}; rollback was incomplete for {} file(s) ({}); {recorded}",
            paths.len(),
            paths.join(", ")
        ))
    }

    fn apply(&self, plan: &Planned) -> Result<Entry> {
        // Re-check at mutation time; the preflight result may be stale. The
        // source hash was already taken at preflight (see `Planned`) so the
        // gap between this check and the write in `place` stays small.
        check_ancestors(&self.game, &plan.relative)?;
        let mut entry = Entry {
            relative_path: plan.relative.clone(),
            source_hash: plan.source_hash.clone(),
            size: fs::metadata(&plan.source)?.len(),
            deployment_method: Method::Copy,
            overwrote_existing: false,
            backup_relative_path: None,
        };
        if let Some(backup) = &plan.backup {
            move_no_clobber(&plan.destination, backup)?;
            entry.overwrote_existing = true;
            entry.backup_relative_path = Some(plan.relative.clone());
        }
        match self.place(
            &plan.source,
            &plan.destination,
            &plan.relative,
            &entry.source_hash,
        ) {
            Ok(method) => {
                entry.deployment_method = method;
                Ok(entry)
            }
            Err(error) => {
                if let Some(backup) = &plan.backup
                    && let Err(restore) = move_no_clobber(backup, &plan.destination)
                {
                    return Err(error.context(format!(
                        "the displaced original could not be put back ({restore}); it remains at {}",
                        backup.display()
                    )));
                }
                Err(error)
            }
        }
    }

    /// Materialize `source` at `destination` without ever replacing an existing
    /// file: a hardlink, or a copy published with no-clobber semantics. Nothing
    /// is left at `destination` on failure. A write that lands outside the game
    /// tree (an ancestor swapped for a symlink after the check) is undone,
    /// including any directories `create_dir_all` made on the way there.
    fn place(
        &self,
        source: &Path,
        destination: &Path,
        relative: &str,
        source_hash: &str,
    ) -> Result<Method> {
        let parent = destination
            .parent()
            .context("Deployment path needs a parent")?;
        // Re-check right before create_dir_all: this is the last read before
        // the write below, narrowing the window in which an ancestor could
        // be swapped for a symlink between the caller's check and this write.
        check_ancestors(&self.game, relative)?;
        let existing_ancestor = parent
            .ancestors()
            .find(|candidate| fs::symlink_metadata(candidate).is_ok())
            .map(Path::to_path_buf);
        fs::create_dir_all(parent)?;
        let method = match fs::hard_link(source, destination) {
            Ok(()) => Method::Hardlink,
            Err(error) if error.kind() == ErrorKind::AlreadyExists => bail!(
                "{} appeared after the preflight; it was left untouched",
                destination.display()
            ),
            Err(_) => {
                let mut input = fs::File::open(source)?;
                let mut temp = tempfile::NamedTempFile::new_in(parent)?;
                let metadata = input.metadata()?;
                std::io::copy(&mut input, temp.as_file_mut())?;
                temp.as_file().set_modified(metadata.modified()?)?;
                fs::set_permissions(temp.path(), metadata.permissions())?;
                temp.as_file().sync_all()?;
                temp.persist_noclobber(destination).map_err(|e| e.error)?;
                Method::Copy
            }
        };
        let inside = fs::canonicalize(parent).is_ok_and(|real| real.starts_with(&self.game));
        if !inside {
            if hash(destination).is_ok_and(|bytes| bytes.eq_ignore_ascii_case(source_hash)) {
                let _ = fs::remove_file(destination);
            }
            remove_created_dirs(parent, existing_ancestor.as_deref());
            bail!(
                "{} resolved outside the game directory during deployment",
                destination.display()
            );
        }
        Ok(method)
    }

    /// Undo one applied file: delete it only while it still holds the bytes this
    /// run deployed, then move the displaced original back without clobbering.
    /// Returns false when either step could not be completed.
    fn undo_one(&self, plan: &Planned, entry: &Entry) -> bool {
        let cleared = match fs::symlink_metadata(&plan.destination) {
            Ok(meta) if meta.is_file() => {
                hash(&plan.destination)
                    .is_ok_and(|bytes| bytes.eq_ignore_ascii_case(&entry.source_hash))
                    && fs::remove_file(&plan.destination).is_ok()
            }
            Ok(_) => false,
            Err(error) => error.kind() == ErrorKind::NotFound,
        };
        let restored = match &plan.backup {
            Some(saved) if cleared => move_no_clobber(saved, &plan.destination).is_ok(),
            Some(_) => false,
            None => true,
        };
        if cleared {
            prune(&self.game, plan.destination.parent());
        }
        cleared && restored
    }

    /// Undo a batch newest first. Returns the entries that could not be undone.
    fn roll_back(&self, done: &[(&Planned, Entry)], backup: &Path) -> Vec<Entry> {
        let mut left = Vec::new();
        for (plan, entry) in done.iter().rev() {
            if !self.undo_one(plan, entry) {
                left.push(entry.clone());
            }
        }
        remove_empty_tree(backup);
        left
    }

    /// Deploy what is staged so far for a component that may already have a
    /// manifest, without finishing it: the barrier before a Patcher, Execute or
    /// Run step, so the process sees the staged bytes in the live game tree.
    ///
    /// - With no manifest this is `deploy_report`.
    /// - A staged file the manifest does not own is deployed as in `deploy_report`
    ///   (a displaced game file is backed up).
    /// - An owned file whose staged bytes still equal the manifest hash is skipped.
    /// - An owned file whose staged bytes changed replaces the live file only when
    ///   the live bytes still equal the manifest hash; the entry keeps its original
    ///   backup. Anything else fails closed before the game tree changes.
    /// - Owned entries with no staged file stay untouched.
    ///
    /// The whole batch rolls back on failure and the manifest is saved once.
    /// `DeployedUtc` is left unchanged: it is ownership and purge order.
    pub fn deploy_append(
        &self,
        component: &str,
        name: Option<String>,
    ) -> Result<(Manifest, Vec<String>)> {
        let id = component_id(component)?;
        let Some(manifest) = self.manifest(&id)? else {
            return self.deploy_report(component, name);
        };
        self.ensure_exclusive_game()?;
        let staged = self.staged_directory(component, &id)?;
        let backup = self.backup(&id);
        let foreign = self.foreign_index(&id)?;
        let label = name
            .clone()
            .or_else(|| manifest.component_name.clone())
            .unwrap_or_else(|| id.clone());
        let owned: BTreeMap<String, usize> = manifest
            .entries
            .iter()
            .enumerate()
            .map(|(index, entry)| {
                (
                    crate::unicode_case::ordinal_key(&entry.relative_path),
                    index,
                )
            })
            .collect();
        let mut warnings = Vec::new();

        // Preflight: (plan, owned entry index when it replaces a live owned file).
        let mut plans: Vec<(Planned, Option<usize>)> = Vec::new();
        let mut seen = BTreeSet::new();
        for item in walkdir::WalkDir::new(&staged)
            .min_depth(1)
            .sort_by_file_name()
        {
            let item = item?;
            let kind = item.file_type();
            if kind.is_dir() {
                continue;
            }
            ensure!(
                !kind.is_symlink(),
                "Symlinks are unsupported in staged trees: {}",
                item.path().display()
            );
            ensure!(
                kind.is_file(),
                "Unsupported special file in staged tree: {}",
                item.path().display()
            );
            let raw = item
                .path()
                .strip_prefix(&staged)?
                .to_string_lossy()
                .replace('\\', "/");
            let (destination, relative) = resolve_case(&self.game, &relative_parts(&raw)?)?;
            ensure!(
                seen.insert(crate::unicode_case::ordinal_key(&relative)),
                "Staged files differ only by case and would both deploy to {relative}"
            );
            check_ancestors(&self.game, &relative)?;
            if let Some(&index) = owned.get(&crate::unicode_case::ordinal_key(&relative)) {
                let entry = &manifest.entries[index];
                let staged_hash = hash(item.path())?;
                if staged_hash.eq_ignore_ascii_case(&entry.source_hash) {
                    continue;
                }
                let live_matches = fs::symlink_metadata(&destination)
                    .is_ok_and(|meta| meta.is_file())
                    && hash(&destination)?.eq_ignore_ascii_case(&entry.source_hash);
                ensure!(
                    live_matches,
                    "'{relative}' is owned by {label} but the live file changed since it was deployed; refusing to replace it"
                );
                plans.push((
                    Planned {
                        source: item.path().to_path_buf(),
                        destination,
                        relative,
                        source_hash: staged_hash,
                        backup: None,
                    },
                    Some(index),
                ));
                continue;
            }
            let backup_path = match fs::symlink_metadata(&destination) {
                Ok(meta) if meta.is_file() => {
                    let path = backup.join(relative_parts(&relative)?);
                    ensure!(
                        fs::symlink_metadata(&path).is_err(),
                        "An earlier backup for this component is still present at {}. Restore or remove it before deploying again.",
                        path.display()
                    );
                    Some(path)
                }
                Ok(_) => bail!(
                    "Deployment target is not a regular file: {}",
                    destination.display()
                ),
                Err(error) if error.kind() == ErrorKind::NotFound => None,
                Err(error) => return Err(error.into()),
            };
            if let Some((owner, owner_utc)) =
                foreign.get(&crate::unicode_case::ordinal_key(&relative))
            {
                // This manifest keeps its older DeployedUtc, so taking a path a
                // newer deployment owns would invert the backup chain: that
                // owner's uninstall could no longer hand its original back.
                ensure!(
                    *owner_utc <= manifest.deployed_utc,
                    "'{relative}' is owned by component '{owner}', deployed after {label}. Appending it would break that component's backup chain; uninstall '{owner}' first."
                );
                warnings.push(format!(
                    "Conflict: '{relative}' from component '{label}' is already deployed by component '{owner}'. The new file will overwrite it."
                ));
            }
            let source_hash = hash(item.path())?;
            plans.push((
                Planned {
                    source: item.path().to_path_buf(),
                    destination,
                    relative,
                    source_hash,
                    backup: backup_path,
                },
                None,
            ));
        }

        // Replaced owned files are parked here so a failed batch can put them back.
        let pending = self.root.join("append-pending");
        let parking = pending.join(&id);
        ensure!(
            fs::symlink_metadata(&parking).is_err(),
            "An interrupted append left files in {}. Move them back or remove them first.",
            parking.display()
        );
        let mut done: Vec<(&Planned, Entry, Option<usize>)> = Vec::new();
        let mut parked: Vec<(PathBuf, PathBuf)> = Vec::new();
        let mut failure = None;
        for (plan, replaces) in &plans {
            if replaces.is_some() {
                let park = parking.join(relative_parts(&plan.relative)?);
                if let Err(error) = check_ancestors(&self.game, &plan.relative)
                    .and_then(|()| move_no_clobber(&plan.destination, &park))
                {
                    failure = Some((plan, error));
                    break;
                }
                parked.push((park, plan.destination.clone()));
            }
            match self.apply(plan) {
                Ok(entry) => done.push((plan, entry, *replaces)),
                Err(error) => {
                    failure = Some((plan, error));
                    break;
                }
            }
        }
        // Undo newest first; returns stranded new entries and notes on replaced files.
        let undo = |failed: Option<&Planned>| -> (Vec<Entry>, Vec<String>) {
            let mut left = Vec::new();
            let mut notes = Vec::new();
            if let Some(plan) = failed {
                left.extend(stranded(plan));
            }
            for (plan, entry, replaces) in done.iter().rev() {
                if !self.undo_one(plan, entry) && replaces.is_none() {
                    left.push(entry.clone());
                }
            }
            for (park, destination) in parked.iter().rev() {
                if let Err(error) = move_no_clobber(park, destination) {
                    notes.push(format!(
                        "the earlier deployed copy of {} stays at {} ({error})",
                        destination.display(),
                        park.display()
                    ));
                }
            }
            remove_empty_tree(&backup);
            remove_empty_tree(&pending);
            (left, notes)
        };
        let finish = |error: anyhow::Error, what: String, failed: Option<&Planned>| {
            let (left, notes) = undo(failed);
            let error = self.abort(manifest.clone(), left, error, &what);
            if notes.is_empty() {
                error
            } else {
                error.context(notes.join("; "))
            }
        };
        if let Some((plan, error)) = failure {
            return Err(finish(
                error,
                format!("Append deploy of {label} failed at {}", plan.relative),
                Some(plan),
            ));
        }
        let mut updated = manifest.clone();
        for (_, entry, replaces) in &done {
            match replaces {
                Some(index) => {
                    let old = &mut updated.entries[*index];
                    old.source_hash = entry.source_hash.clone();
                    old.size = entry.size;
                    old.deployment_method = entry.deployment_method.clone();
                }
                None => updated.entries.push(entry.clone()),
            }
        }
        if name.as_deref().is_some_and(|name| !name.trim().is_empty()) {
            updated.component_name = name;
        }
        // DeployedUtc is ownership order; appending keeps the original value.
        if let Err(error) = self.save(&updated) {
            return Err(finish(
                error,
                "Deployment manifest could not be saved".into(),
                None,
            ));
        }
        let _ = fs::remove_dir_all(&parking);
        remove_empty_tree(&pending);
        Ok((updated, warnings))
    }
}

/// The entry to keep when a failed apply displaced an original it could not
/// put back: the original stays recorded as this plan's backup.
fn stranded(plan: &Planned) -> Option<Entry> {
    let backup = plan.backup.as_ref()?;
    if !fs::symlink_metadata(backup).is_ok_and(|meta| meta.is_file()) {
        return None;
    }
    Some(Entry {
        relative_path: plan.relative.clone(),
        source_hash: plan.source_hash.clone(),
        size: fs::metadata(&plan.source).map_or(0, |meta| meta.len()),
        deployment_method: Method::Copy,
        overwrote_existing: true,
        backup_relative_path: Some(plan.relative.clone()),
    })
}
