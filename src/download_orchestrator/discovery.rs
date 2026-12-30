//! Execution-time provider page discovery for Nexus Mods and DeadlyStream targets.
use super::{
    AcquisitionPlan, PlanOptions, PlannedSkip, RunSettings, deadlystream_files,
    diagnostic_resource, existing_valid, find_existing, resolution_allows,
    select_eligible_nexus_files, shared_destinations,
};
use crate::{
    Guide,
    acquisition::{ArchiveTarget, OriginRequirement, SkipReason, Source},
    download,
    download_hosts::{Provider, deadlystream},
    download_plan, download_queue,
    updates::NexusClient,
};
use anyhow::{Context, Result, ensure};
use serde::Serialize;
use std::{
    collections::BTreeMap,
    path::PathBuf,
    sync::{
        Mutex,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    },
};

/// Nexus file categories a bare mod page downloads, as C# `ResolveDownloadLinksAsync`:
/// OPTIONAL and every other category are left out.
pub(super) const NEXUS_PAGE_CATEGORIES: [&str; 3] = ["MAIN", "UPDATE", "MISCELLANEOUS"];

/// Game domain and mod id of a Nexus mod-page URL, plus its `file_id` query, if any.
pub(super) fn nexus_page(url: &str) -> Result<(String, u64, Option<u64>)> {
    let parsed = reqwest::Url::parse(url)?;
    let segments: Vec<&str> = parsed
        .path_segments()
        .map(Iterator::collect)
        .unwrap_or_default();
    ensure!(
        segments.len() >= 3 && segments[1].eq_ignore_ascii_case("mods"),
        "Nexus URL is not a mod page"
    );
    let mod_id = segments[2].parse().context("Nexus URL has no mod id")?;
    let file_id = parsed
        .query_pairs()
        .find(|(key, _)| key.eq_ignore_ascii_case("file_id"))
        .and_then(|(_, value)| value.parse::<u64>().ok());
    Ok((segments[0].to_ascii_lowercase(), mod_id, file_id))
}

/// The page URL of an unnamed target whose Nexus origin names no file: the only kind
/// `discover` expands.
fn bare_nexus_page(target: &ArchiveTarget) -> Option<(&str, OriginRequirement)> {
    if target.filename.is_some() {
        return None;
    }
    target.sources.iter().find_map(|source| match source {
        Source::Origin {
            url,
            provider: Provider::Nexus,
            requires,
        } if !url.trim_start().to_ascii_lowercase().starts_with("nxm://")
            && nexus_page(url).is_ok()
            // Any `file_id` key, even an unparsable one, names a file: never expand it.
            && !reqwest::Url::parse(url).is_ok_and(|parsed| {
                parsed
                    .query_pairs()
                    .any(|(key, _)| key.eq_ignore_ascii_case("file_id"))
            }) =>
        {
            Some((url.as_str(), *requires))
        }
        _ => None,
    })
}

/// The page URL of an unnamed target whose DeadlyStream origin names no file: the only
/// DeadlyStream kind `discover` expands.
fn bare_deadlystream_page(target: &ArchiveTarget) -> Option<&str> {
    if target.filename.is_some() {
        return None;
    }
    target.sources.iter().find_map(|source| match source {
        Source::Origin {
            url,
            provider: Provider::DeadlyStream,
            ..
        } if deadlystream::page_url(url).is_ok() => Some(url.as_str()),
        _ => None,
    })
}

/// Expands one bare DeadlyStream page target into one named target per selected file
/// its page offers, as `expand_nexus_page` does. Each named target keeps the page as its
/// Origin, which `run` reads again to reach that archive, since links and cookies belong
/// to one session. `Err` leaves the target as planned.
fn expand_deadlystream_page(
    guide: &Guide,
    target: &ArchiveTarget,
    files: Result<Vec<deadlystream::File>>,
    options: &PlanOptions,
    result: &mut AcquisitionPlan,
    present: &mut Vec<(usize, PathBuf)>,
    filename_selection: &mut download_plan::SelectionContext<'_>,
) -> Result<()> {
    let component = guide
        .components
        .iter()
        .find(|component| component.guid == target.component_guid)
        .with_context(|| {
            format!(
                "Component {} is no longer in the guide",
                target.component_guid
            )
        })?;
    let files = files?;
    let names: Vec<String> = files
        .iter()
        .map(|file| file.name.clone())
        .filter(|name| resolution_allows(options.resolution, name))
        .collect();
    let mut selected = filename_selection.select(component, &target.registry_url, &names)?;
    // An incidental readme or sample alongside a mod archive should not
    // cause the component download to fail. Keep loose files the guide uses.
    if selected.iter().any(|name| archive_name(name)) {
        let mut skipped = Vec::new();
        selected.retain(|name| {
            let keep = archive_name(name)
                || filename_selection.requires_archive(name)
                || filename_selection.allows_loose(component, name);
            if !keep {
                skipped.push(name.clone());
            }
            keep
        });
        if !skipped.is_empty() {
            result.warnings.push(format!(
                "{}: skipped loose files without a guide file action: {}",
                diagnostic_resource(&target.registry_url),
                skipped.join(", ")
            ));
        }
    }
    if selected.is_empty() {
        // As `plan` drops named files the component's Extract patterns do not need.
        result.warnings.push(format!(
            "{}: no archive of this DeadlyStream page is needed by this component's Extract instructions",
            diagnostic_resource(&target.registry_url)
        ));
        return Ok(());
    }
    // One authored hash identifies one archive; which sibling it means is unknown.
    ensure!(
        selected.len() == 1 || target.expected_sha256.is_none(),
        "The authored ContentHashSHA256 identifies one archive, but {} archives of this DeadlyStream page match; name the file under Files",
        selected.len()
    );
    let single = selected.len() == 1;
    for name in selected {
        let sources = target
            .sources
            .iter()
            .filter(|source| single || !matches!(source, Source::Peer { .. }))
            .cloned()
            .collect();
        // Verified later, with every other present archive of this discovery.
        if let Some(path) = find_existing(&result.source_dir, &name) {
            present.push((result.targets.len(), path));
        }
        result.targets.push(ArchiveTarget {
            component_guid: target.component_guid.clone(),
            registry_url: target.registry_url.clone(),
            filename: Some(name),
            expected_sha256: target.expected_sha256.clone(),
            sources,
            shared_destination: None,
        });
    }
    if !single
        && target
            .sources
            .iter()
            .any(|s| matches!(s, Source::Peer { .. }))
    {
        result.warnings.push(format!(
            "{}: the page has several archives but a torrent holds one; peers not used",
            diagnostic_resource(&target.registry_url)
        ));
    }
    Ok(())
}

/// A file name the archive reader can take by its extension: the guide archive types
/// (`engine::is_archive`) plus `.tgz`.
fn archive_name(name: &str) -> bool {
    crate::engine::is_archive(name)
        || std::path::Path::new(name)
            .extension()
            .is_some_and(|extension| extension.eq_ignore_ascii_case("tgz"))
}

/// Expands one bare Nexus page target. `Err` leaves the target as planned.
#[allow(clippy::too_many_arguments)]
fn expand_nexus_page(
    guide: &Guide,
    target: &ArchiveTarget,
    page: &str,
    options: &PlanOptions,
    client: &mut NexusClient,
    result: &mut AcquisitionPlan,
    present: &mut Vec<(usize, PathBuf)>,
    filename_selection: &mut download_plan::SelectionContext<'_>,
) -> Result<()> {
    let cancelled = filename_selection.cancelled();
    let (game_domain, mod_id, _) = nexus_page(page)?;
    let component = guide
        .components
        .iter()
        .find(|component| component.guid == target.component_guid)
        .with_context(|| {
            format!(
                "Component {} is no longer in the guide",
                target.component_guid
            )
        })?;
    let files = client.get_mod_files_with_cancel(&game_domain, &mod_id.to_string(), cancelled)?;
    let eligible = select_eligible_nexus_files(
        &files,
        page,
        component,
        &target.registry_url,
        guide.guide_date_epoch(),
    );
    ensure!(
        !eligible.is_empty(),
        "Nexus mod {mod_id} lists no MAIN, UPDATE or MISCELLANEOUS file"
    );
    for (index, file) in eligible.iter().enumerate() {
        download::one_component(&file.file_name).with_context(|| {
            format!(
                "Nexus mod {mod_id} lists an unsafe file name {:?}",
                file.file_name
            )
        })?;
        ensure!(
            file.file_id > 0,
            "Nexus mod {mod_id} lists {} without a file id",
            file.file_name
        );
        // Two eligible files with one name would publish to one path: never pick one.
        ensure!(
            !eligible[..index]
                .iter()
                .any(|other| other.file_name.eq_ignore_ascii_case(&file.file_name)),
            "Nexus mod {mod_id} lists more than one eligible file named {}; name the file id under the URL",
            file.file_name
        );
    }
    let names: Vec<String> = eligible
        .iter()
        .map(|file| file.file_name.clone())
        .filter(|name| resolution_allows(options.resolution, name))
        .collect();
    let selected = filename_selection.select(component, &target.registry_url, &names)?;
    if selected.is_empty() {
        // As `plan` drops named files the component's Extract patterns do not need.
        result.warnings.push(format!(
            "{}: no eligible file of Nexus mod {mod_id} is needed by this component's Extract instructions",
            diagnostic_resource(&target.registry_url)
        ));
        return Ok(());
    }
    // One authored hash identifies one archive; which sibling it means is unknown.
    ensure!(
        selected.len() == 1 || target.expected_sha256.is_none(),
        "The authored ContentHashSHA256 identifies one archive, but {} files of Nexus mod {mod_id} match; name the file under Files",
        selected.len()
    );
    let single = selected.len() == 1;
    for name in selected {
        let file = eligible
            .iter()
            .find(|file| file.file_name == name)
            .context("Selected file is not an eligible Nexus file")?;
        let mut url = reqwest::Url::parse(page)?;
        url.query_pairs_mut()
            .append_pair("file_id", &file.file_id.to_string());
        let sources = target
            .sources
            .iter()
            .filter(|source| single || !matches!(source, Source::Peer { .. }))
            .map(|source| match source {
                Source::Origin {
                    provider: Provider::Nexus,
                    requires,
                    ..
                } => Source::Origin {
                    url: url.to_string(),
                    provider: Provider::Nexus,
                    requires: *requires,
                },
                other => other.clone(),
            })
            .collect();
        // Verified later, with every other present archive of this discovery.
        if let Some(path) = find_existing(&result.source_dir, &name) {
            present.push((result.targets.len(), path));
        }
        result.targets.push(ArchiveTarget {
            component_guid: target.component_guid.clone(),
            registry_url: target.registry_url.clone(),
            filename: Some(name),
            expected_sha256: target.expected_sha256.clone(),
            sources,
            shared_destination: None,
        });
    }
    if !single
        && target
            .sources
            .iter()
            .any(|s| matches!(s, Source::Peer { .. }))
    {
        result.warnings.push(format!(
            "{}: the page has several archives but a torrent holds one; peers not used",
            diagnostic_resource(&target.registry_url)
        ));
    }
    Ok(())
}

/// Execution-time page discovery; `plan` and dry-run never call it. DeadlyStream pages
/// expand too, see [`discover_with_loopback_ca`]. Each unnamed
/// target whose Nexus origin is a mod page without `file_id` becomes one named target per
/// selected MAIN, UPDATE or MISCELLANEOUS file, filtered by the component's `Files` flags
/// and Extract patterns as `plan` filters named files. Callers show and run the returned
/// plan, so events, rows and outcomes share its indices. A page that cannot be expanded
/// safely (API failure, no or duplicate eligible names, one authored hash for several
/// files) stays as planned, fails at run, and adds its reason to `warnings`.
pub fn discover(
    guide: &Guide,
    plan: &AcquisitionPlan,
    options: &PlanOptions,
    settings: &RunSettings,
    cancelled: &AtomicBool,
) -> Result<AcquisitionPlan> {
    discover_with_loopback_ca(guide, plan, options, settings, cancelled, None)
}

/// As [`discover`], with the run's per-invocation loopback CA, which a DeadlyStream
/// fixture base needs. An unnamed target whose DeadlyStream origin is a page becomes one
/// named target per archive the page offers that the component's `Files` flags and
/// Extract patterns select, over an anonymous session made here (never in `plan`). A page
/// a gate, missing CSRF key or changed layout stops stays as planned, fails or ends
/// manual at run, and adds its reason to `warnings`.
pub fn discover_with_loopback_ca(
    guide: &Guide,
    plan: &AcquisitionPlan,
    options: &PlanOptions,
    settings: &RunSettings,
    cancelled: &AtomicBool,
    loopback_ca: Option<&download::LoopbackCa>,
) -> Result<AcquisitionPlan> {
    discover_observed(
        guide,
        plan,
        options,
        settings,
        cancelled,
        loopback_ca,
        |_| {},
    )
}

/// Which part of execution-time discovery a [`DiscoveryProgress`] counts.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub enum DiscoveryStage {
    /// Provider pages listed for their archive names.
    Pages,
    /// Archives already in the mod folder, hashed and test-read before they are skipped.
    ExistingFiles,
}

/// One finished step of discovery, which runs before the first
/// [`AcquisitionEvent`](crate::acquisition::AcquisitionEvent).
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DiscoveryProgress {
    pub stage: DiscoveryStage,
    pub done: usize,
    pub total: usize,
}

/// As [`discover_with_loopback_ca`], reporting progress. DeadlyStream pages are listed
/// and present archives verified on up to `settings.workers` threads (bounded to 1..=32),
/// so a large selection does not wait on one request or one archive at a time. Filename
/// selection and the returned plan keep plan order, exactly as one sequential pass would.
/// `observe` may be called from those threads, one call at a time.
pub fn discover_observed(
    guide: &Guide,
    plan: &AcquisitionPlan,
    options: &PlanOptions,
    settings: &RunSettings,
    cancelled: &AtomicBool,
    loopback_ca: Option<&download::LoopbackCa>,
    observe: impl FnMut(DiscoveryProgress) + Send,
) -> Result<AcquisitionPlan> {
    let workers = settings.workers.clamp(1, 32);
    let observe = Mutex::new(observe);
    let report = |stage, done: &AtomicUsize, total| {
        let done = done.fetch_add(1, Ordering::SeqCst) + 1;
        if let Ok(mut observe) = observe.lock() {
            observe(DiscoveryProgress { stage, done, total });
        }
    };

    // Every page listing is independent network work: run them together up front.
    let pages: Vec<(usize, &str)> = plan
        .targets
        .iter()
        .enumerate()
        .filter_map(|(index, target)| bare_deadlystream_page(target).map(|page| (index, page)))
        .collect();
    let total = pages.len();
    let done = AtomicUsize::new(0);
    let mut listings: BTreeMap<usize, Result<Vec<deadlystream::File>>> =
        download_queue::run_ordered(pages, workers.min(total.max(1)), |_, (index, page)| {
            if cancelled.load(Ordering::SeqCst) {
                return (index, None);
            }
            let files = deadlystream_files(page, settings, loopback_ca, cancelled);
            report(DiscoveryStage::Pages, &done, total);
            (index, Some(files))
        })?
        .into_iter()
        .filter_map(|(index, files)| files.map(|files| (index, files)))
        .collect();

    let mut filename_selection =
        download_plan::SelectionContext::new(Some(&plan.source_dir), cancelled)?
            .with_guide(guide)?;
    let mut result = AcquisitionPlan {
        targets: Vec::new(),
        ..plan.clone()
    };
    // (index in `result.targets`, existing file of that name) for every expanded target.
    let mut present: Vec<(usize, PathBuf)> = Vec::new();
    let mut nexus: Option<NexusClient> = None;
    let mut premium: Option<bool> = None;
    for (index, target) in plan.targets.iter().enumerate() {
        if bare_deadlystream_page(target).is_some() {
            let Some(files) = listings.remove(&index) else {
                // Stopped before this page was listed.
                result.targets.push(target.clone());
                continue;
            };
            if cancelled.load(Ordering::SeqCst) {
                result.targets.push(target.clone());
                continue;
            }
            // All or nothing per page: a failure keeps no partial expansion.
            let mut expanded = AcquisitionPlan {
                source_dir: result.source_dir.clone(),
                peer_mode: result.peer_mode,
                targets: Vec::new(),
                skipped: Vec::new(),
                warnings: Vec::new(),
            };
            let mut found = Vec::new();
            match expand_deadlystream_page(
                guide,
                target,
                files,
                options,
                &mut expanded,
                &mut found,
                &mut filename_selection,
            ) {
                Ok(()) => {
                    let offset = result.targets.len();
                    present.extend(found.into_iter().map(|(at, path)| (offset + at, path)));
                    result.targets.extend(expanded.targets);
                    result.skipped.extend(expanded.skipped);
                    result.warnings.extend(expanded.warnings);
                }
                Err(error) => {
                    if error.is::<download_plan::QualificationError>() {
                        return Err(error);
                    }
                    result
                        .warnings
                        .push(format!("Provider filename discovery failed: {error:#}"));
                    result.targets.push(target.clone());
                }
            }
            continue;
        }
        let Some((page, requires)) = bare_nexus_page(target) else {
            result.targets.push(target.clone());
            continue;
        };
        if cancelled.load(Ordering::SeqCst) {
            result.targets.push(target.clone());
            continue;
        }
        if nexus.is_none() {
            let key = settings.nexus_api_key.clone();
            nexus = Some(match &settings.nexus_api_base {
                Some(base) => NexusClient::with_base_url(key, base)?,
                None => NexusClient::new(key)?,
            });
        }
        let Some(client) = nexus.as_mut() else {
            unreachable!("the Nexus client was just created");
        };
        // A free, invalid or unvalidated key cannot download these files anyway: leave the
        // page as planned, so `run` reports its one gate, with no file-list request.
        if requires == OriginRequirement::NexusPremium {
            let premium = *premium.get_or_insert_with(|| {
                client
                    .validate_with_cancel(cancelled)
                    .is_ok_and(|result| result.is_valid && result.is_premium)
            });
            if !premium {
                result.targets.push(target.clone());
                continue;
            }
        }
        // All or nothing per page: a failure keeps no partial expansion.
        let mut expanded = AcquisitionPlan {
            source_dir: result.source_dir.clone(),
            peer_mode: result.peer_mode,
            targets: Vec::new(),
            skipped: Vec::new(),
            warnings: Vec::new(),
        };
        let mut found = Vec::new();
        match expand_nexus_page(
            guide,
            target,
            page,
            options,
            client,
            &mut expanded,
            &mut found,
            &mut filename_selection,
        ) {
            Ok(()) => {
                let offset = result.targets.len();
                present.extend(found.into_iter().map(|(at, path)| (offset + at, path)));
                result.targets.extend(expanded.targets);
                result.skipped.extend(expanded.skipped);
                result.warnings.extend(expanded.warnings);
            }
            Err(error) => {
                if error.is::<download_plan::QualificationError>() {
                    return Err(error);
                }
                result
                    .warnings
                    .push(format!("Provider filename discovery failed: {error:#}"));
                result.targets.push(target.clone());
            }
        }
    }

    // A present archive that hashes and reads cleanly is skipped instead of fetched.
    // Each check reads the whole archive, so the checks share the worker threads too.
    let total = present.len();
    let done = AtomicUsize::new(0);
    let targets = &result.targets;
    let valid: BTreeMap<usize, PathBuf> =
        download_queue::run_ordered(present, workers.min(total.max(1)), |_, (at, path)| {
            let valid = existing_valid(
                &path,
                targets[at].expected_sha256.as_deref(),
                &options.archive,
                cancelled,
            );
            report(DiscoveryStage::ExistingFiles, &done, total);
            valid.then_some((at, path))
        })?
        .into_iter()
        .flatten()
        .collect();
    if !valid.is_empty() {
        let mut kept = Vec::with_capacity(result.targets.len());
        for (at, target) in std::mem::take(&mut result.targets).into_iter().enumerate() {
            match valid.get(&at) {
                Some(path) => result.skipped.push(PlannedSkip {
                    component_guid: target.component_guid,
                    registry_url: target.registry_url,
                    filename: target.filename,
                    reason: SkipReason::AlreadyPresent,
                    path: Some(path.clone()),
                    detail: None,
                }),
                None => kept.push(target),
            }
        }
        result.targets = kept;
    }
    let links = shared_destinations(&result.targets, cancelled)?;
    for (target, link) in result.targets.iter_mut().zip(links) {
        target.shared_destination = link;
    }
    Ok(result)
}
