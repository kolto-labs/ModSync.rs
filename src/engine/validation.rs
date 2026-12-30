//! Pre-install validation, prediction, destination/FOMOD gates, and conflict analysis.
use super::*;
use std::collections::btree_map;

/// Whether a Patcher Destination is `<<gameDirectory>>` or `<<kotorDirectory>>`,
/// ignoring case (`OrdinalIgnoreCase`), as C# `ParseDestinationWithAction` accepts
/// it. C# then checks it as a path, so only the exact spelling resolves.
fn game_placeholder(raw: &str) -> bool {
    ["<<gameDirectory>>", "<<kotorDirectory>>"]
        .iter()
        .any(|root| crate::unicode_case::ordinal_eq(raw, root))
}

/// What a component's Extract steps would extract; see `Engine::archive_members`.
struct ArchiveMembers<'a> {
    members: BTreeSet<String>,
    has_archives: bool,
    /// An archive only an option that is not chosen extracts could not be listed.
    unknown: bool,
    missing: Vec<&'a Instruction>,
}

/// Whether an instruction is one of the component's own (not an option's).
fn is_top_level(component: &Component, instruction: &Instruction) -> bool {
    component
        .instructions
        .iter()
        .any(|own| std::ptr::eq(own, instruction))
}

/// The errors C#'s Environment stage logs for each selected component
/// (`InstallationService.ValidateInstallationEnvironmentAsync`): a Restriction that
/// names a selected component or immediate option, then a Dependency that names one
/// not selected. As C# `FindComponentsFromGuidList`, a GUID that names neither is
/// skipped here (the later stages refuse it). `selected` is the Conflicts stage's set.
fn environment_relations(
    guide: &Guide,
    components: &[&Component],
    selected: &BTreeSet<String>,
) -> Vec<String> {
    use crate::guid::{eq_ascii, key_ascii};
    let selected: BTreeSet<_> = selected.iter().map(|id| key_ascii(id)).collect();
    let find = |id: &String| {
        guide.components.iter().find_map(|component| {
            if eq_ascii(&component.guid, id) {
                Some(component)
            } else {
                component
                    .options
                    .iter()
                    .find(|option| eq_ascii(&option.guid, id))
            }
        })
    };
    let mut errors = Vec::new();
    for component in components {
        for found in component.restrictions.iter().filter_map(&find) {
            if selected.contains(&key_ascii(&found.guid)) {
                errors.push(format!(
                    "Cannot install '{}' due to '{}' being selected for install.",
                    component.name, found.name
                ));
            }
        }
        for found in component.dependencies.iter().filter_map(&find) {
            if !selected.contains(&key_ascii(&found.guid)) {
                errors.push(format!(
                    "Cannot install '{}' due to '{}' not being selected for install.",
                    component.name, found.name
                ));
            }
        }
    }
    errors
}

impl Engine {
    pub fn validate(mut self, guide: &Guide, mut emit: impl FnMut(Event)) -> Result<()> {
        recovery::ensure_clean(&self.settings.roots)?;
        self.verify_completion_for_backend(guide, self.completed.len())?;
        // C# runs FomodConfigurationGate on every validate path, not only the report.
        self.fomod_gate(guide, &mut emit)?;
        self.destination_gate(guide)?;
        self.archive_source_gate(guide)?;
        self.run(guide, &mut emit)
    }

    /// Use exactly the install engine's read-only simulation and retain its
    /// resulting inventory for authoring. No external patcher is launched.
    pub fn predict(mut self, guide: &Guide) -> Result<Prediction> {
        self.exact_patcher_prediction = true;
        recovery::ensure_clean(&self.settings.roots)?;
        recovery::verify_completion(&self.settings.roots, guide, self.completed.len())?;
        let mut events = Vec::new();
        self.fomod_gate(guide, &mut |event| events.push(event))?;
        self.destination_gate(guide)?;
        self.archive_source_gate(guide)?;
        self.begin_filesystem_trace()?;
        self.run(guide, &mut |event| events.push(event))?;
        self.finish_filesystem_trace()?;
        let mut entries = Vec::with_capacity(self.files.len() + self.directories.len());
        for path in self.directories.values() {
            entries.push(PredictedEntry {
                path: path.clone(),
                directory: true,
                content_known: true,
                bytes: None,
            });
        }
        for (path, content) in self.files.values() {
            let known = !matches!(content, Content::Unknown);
            entries.push(PredictedEntry {
                path: path.clone(),
                directory: false,
                content_known: known,
                bytes: if known {
                    Some(content.open()?.metadata()?.len())
                } else {
                    None
                },
            });
        }
        entries.sort_by(|a, b| a.path.cmp(&b.path));
        Ok(Prediction { entries, events })
    }

    /// C# validates every Copy, Move, CleanList and DelDuplicate Destination of the
    /// selected components and their immediate options before installing
    /// (`ComponentValidation.ParseDestinationWithAction`) and refuses one with a part
    /// `PathValidator.IsValidPath` refuses (`invalid_destination`), which the archive
    /// stage reports. Plain validate and install refuse it here, before any
    /// simulation or write, for the same steps that stage checks (instruction
    /// conditions met). A Destination that does not resolve is left to the
    /// simulation, which reports it as before.
    pub(super) fn destination_gate(&self, guide: &Guide) -> Result<()> {
        let mut selected = selected_guid_keys(guide);
        selected.extend(self.completed.iter().cloned());
        for component in guide.components.iter().filter(|component| {
            component.is_selected
                && !self
                    .completed
                    .contains(&crate::guid::key_ascii(&component.guid))
        }) {
            let owners = std::iter::once((None, component)).chain(
                component
                    .options
                    .iter()
                    .map(|option| (Some(&option.name), option)),
            );
            for (option, owner) in owners {
                for (n, instruction) in owner.instructions.iter().enumerate() {
                    if matches!(
                        instruction.action.as_str(),
                        "Copy" | "CopyFile" | "ExtractTo" | "Move" | "CleanList" | "DelDuplicate"
                    ) && invalid_destination(&instruction.destination)
                        && applies_with(&selected, instruction)
                        && self.path(&instruction.destination, false).is_ok()
                    {
                        let owner = match option {
                            Some(option) => format!("{} / {option}", component.name),
                            None => component.name.clone(),
                        };
                        bail!(
                            "{owner} / step {} ({}): Destination is not a valid path (a `.` part, `..` inside a name or a control character): {}",
                            n + 1,
                            instruction.action,
                            instruction.destination
                        );
                    }
                }
            }
        }
        Ok(())
    }

    /// C# validation, run by the CLI `install` and the desktop Validate step before
    /// installing, refuses a step whose Source in the mod folder none of its
    /// component's archives holds (`ComponentValidation.VerifyExtractPaths`), once
    /// one of them exists; the archive stage reports it. Plain validate and install
    /// refuse it here, before any simulation or write, for the same steps
    /// (`check_archive_sources`). The archives are those of every Extract of the
    /// component and its options, chosen or not, that exist, in step order, as C#
    /// lists them; each is listed only when a Source needs it, at most once, and the
    /// search stops at the first that holds the Source (C# `IsSourcePathInArchives`).
    /// A Source no listed archive holds passes when some archive could not be listed
    /// (`listed_members`); if a step that runs extracts that archive, its Extract
    /// fails as before. A component whose missing archive is extracted by a step
    /// that runs (its own, or a chosen option's) is left to the simulation, which
    /// reports it as before; a missing archive in an option that is not chosen is
    /// left out, as C# leaves it out. A component with no Extract is not checked.
    pub(super) fn archive_source_gate(&self, guide: &Guide) -> Result<()> {
        let mut selected = selected_guid_keys(guide);
        selected.extend(self.completed.iter().cloned());
        let mut listed: BTreeMap<(String, String), Option<BTreeSet<String>>> = BTreeMap::new();
        for component in guide.components.iter().filter(|component| {
            component.is_selected
                && !self
                    .completed
                    .contains(&crate::guid::key_ascii(&component.guid))
        }) {
            let owners: Vec<_> = std::iter::once((None, component))
                .chain(
                    component
                        .options
                        .iter()
                        .map(|option| (Some(&option.name), option)),
                )
                .collect();
            let mut archives: Vec<(PathBuf, PathBuf)> = Vec::new();
            let mut runs_missing = false;
            for (instruction, runs) in Self::archive_check_instructions(component, &selected) {
                self.check_cancelled()?;
                if !matches!(instruction.action.as_str(), "Extract" | "ExtractTo")
                    || instruction.source.is_empty()
                {
                    continue;
                }
                for source in &instruction.source {
                    if runs
                        && self
                            .extraction_sources(instruction, std::slice::from_ref(source), true)?
                            .is_empty()
                    {
                        runs_missing = true;
                    }
                }
                for archive in self.extraction_sources(instruction, &instruction.source, true)? {
                    let destination = self.extraction_target(&archive, instruction)?;
                    let projection = (archive, destination);
                    if !archives.contains(&projection) {
                        archives.push(projection);
                    }
                }
            }
            if archives.is_empty() || runs_missing {
                continue;
            }
            for (option, owner) in &owners {
                for (n, instruction) in owner.instructions.iter().enumerate() {
                    if !applies_with(&selected, instruction) {
                        continue;
                    }
                    self.check_archive_sources(component, instruction, |prefix, pattern| {
                        let mut unknown = false;
                        for (archive, destination) in &archives {
                            let key = (
                                self.path_policy.key(archive),
                                self.path_policy.key(destination),
                            );
                            if !listed.contains_key(&key) {
                                let members = self.listed_members(archive, destination)?;
                                listed.insert(key.clone(), members);
                            }
                            match &listed[&key] {
                                Some(members) => {
                                    if members
                                        .iter()
                                        .any(|member| self.source_matches(prefix, pattern, member))
                                    {
                                        return Ok(Some(true));
                                    }
                                }
                                None => unknown = true,
                            }
                        }
                        Ok((!unknown).then_some(false))
                    })
                    .with_context(|| {
                        let owner = match option {
                            Some(option) => format!("{} / {option}", component.name),
                            None => component.name.clone(),
                        };
                        format!("{owner} / step {} ({})", n + 1, instruction.action)
                    })?;
                }
            }
        }
        Ok(())
    }

    /// The read-only FOMOD configuration gate for plain validate and install. Issues
    /// fail before any simulation or write; warnings are emitted as events.
    pub(super) fn fomod_gate(&mut self, guide: &Guide, emit: &mut impl FnMut(Event)) -> Result<()> {
        // Warnings are emitted even when the gate then fails.
        let (warnings, issues) = self.validate_fomod_configuration(guide);
        for warning in warnings {
            emit(Event {
                component: String::new(),
                step: 0,
                message: format!("WARNING: {warning}"),
            });
        }
        // One issue keeps its own error chain. Several are numbered in gate order in
        // one message: "<n> issues: [1] <first>; [2] <second>; ...".
        let mut issues = issues.into_iter();
        let Some(first) = issues.next() else {
            return Ok(());
        };
        if issues.len() == 0 {
            return Err(first).context("FOMOD configuration check failed");
        }
        let list = std::iter::once(first)
            .chain(issues)
            .enumerate()
            .map(|(index, issue)| format!("[{}] {issue:#}", index + 1))
            .collect::<Vec<_>>();
        Err(anyhow::anyhow!(
            "{} issues: {}",
            list.len(),
            list.join("; ")
        ))
        .context("FOMOD configuration check failed")
    }

    pub fn validate_report(
        self,
        guide: &Guide,
        emit: impl FnMut(Event),
    ) -> crate::validation::Report {
        self.validate_report_with_dry_run(guide, emit, false)
    }

    pub fn validate_report_with_dry_run(
        self,
        guide: &Guide,
        emit: impl FnMut(Event),
        dry_run: bool,
    ) -> crate::validation::Report {
        self.validate_report_with_options(guide, emit, true, dry_run, false)
    }

    pub fn validate_report_with_options(
        self,
        guide: &Guide,
        emit: impl FnMut(Event),
        full_validation: bool,
        dry_run: bool,
        dry_run_only: bool,
    ) -> crate::validation::Report {
        self.validate_report_with_options_observed(
            guide,
            emit,
            full_validation,
            dry_run,
            dry_run_only,
            |_| {},
        )
    }

    /// Observe actual stage starts and completions without changing ordinary events.
    #[allow(clippy::too_many_arguments)]
    pub fn validate_report_with_options_observed(
        self,
        guide: &Guide,
        mut emit: impl FnMut(Event),
        full_validation: bool,
        dry_run: bool,
        dry_run_only: bool,
        mut progress: impl FnMut(crate::validation::StageProgress),
    ) -> crate::validation::Report {
        use crate::validation::{Stage, StageProgress};
        let started = std::time::Instant::now();
        let finish = |report: crate::validation::Report| {
            let report = report.finish();
            crate::telemetry::global().record_validation(
                "guide",
                report.success,
                report.error_count + report.warning_count,
                started.elapsed(),
            );
            report
        };
        let total = usize::from(full_validation) * 3
            + usize::from(!dry_run_only)
            + 1
            + usize::from(dry_run);
        let mut step = 0;
        let mut boundary = |stage, message: &str, complete: bool| {
            if !complete {
                step += 1;
            }
            progress(StageProgress {
                stage,
                step,
                total,
                message: if complete {
                    format!("Completed: {message}")
                } else {
                    message.into()
                },
            });
        };
        let settings = self.settings.clone();
        let fresh_engine = || -> Result<Engine> {
            let mut engine = Engine::new_with_case_insensitive_pathing(
                settings.clone(),
                self.path_policy.case_insensitive,
            )?;
            engine.completed = self.completed.clone();
            engine.checkpoint_resume = self.checkpoint_resume.clone();
            Ok(engine)
        };
        let validated_components: Vec<_> = guide
            .components
            .iter()
            .filter(|component| {
                component.is_selected
                    && !self
                        .completed
                        .contains(&crate::guid::key_ascii(&component.guid))
            })
            .collect();
        let mut report = crate::validation::Report::new(validated_components.len());
        if full_validation {
            boundary(
                Stage::Environment,
                "Validating installation environment",
                false,
            );
            let mut selected = guide.selected_ids();
            selected.extend(
                guide
                    .components
                    .iter()
                    .filter(|component| {
                        self.completed
                            .contains(&crate::guid::key_ascii(&component.guid))
                    })
                    .map(|component| component.guid.clone()),
            );
            let environment = (|| -> Result<()> {
                recovery::ensure_clean(&self.settings.roots)?;
                self.verify_completion_for_backend(guide, self.completed.len())
            })()
            .map_err(|error| format!("{error:#}"));
            let passed = match environment {
                // C#'s Environment stage checks each selected component's
                // Restrictions and Dependencies, then runs its checks (with
                // AttemptFixes), and fails on any error. The full report runs those
                // checks in its ComponentValidation stage, which --dry-run-only
                // skips, so run them here instead in that mode.
                Ok(()) => {
                    let relations = environment_relations(guide, &validated_components, &selected);
                    let outcomes = if dry_run_only {
                        fresh_engine()
                            .and_then(|engine| engine.validate_archives(guide, &mut emit, true))
                    } else {
                        Ok(Vec::new())
                    };
                    match outcomes {
                        Ok(outcomes) => report.environment_components(
                            relations,
                            outcomes,
                            unwritable_root(&self.settings.roots),
                        ),
                        Err(error) => report.push(Stage::Environment, Err(format!("{error:#}"))),
                    }
                }
                environment => report.push(Stage::Environment, environment),
            };
            boundary(
                Stage::Environment,
                "Validating installation environment",
                true,
            );
            if !passed {
                return finish(report);
            }
            boundary(Stage::Conflicts, "Checking conflicts", false);
            report.declared_conflicts(guide, &validated_components, &selected);
            boundary(Stage::Conflicts, "Checking conflicts", true);
            boundary(
                Stage::InstallOrder,
                "Validating mod installation order",
                false,
            );
            let order = guide
                .ordered()
                .map(|_| ())
                .map_err(|error| format!("{error:#}"));
            report.install_order(order);
            boundary(
                Stage::InstallOrder,
                "Validating mod installation order",
                true,
            );
        }
        if !dry_run_only {
            boundary(Stage::ComponentValidation, "Validating mod archives", false);
            let component = fresh_engine()
                .and_then(|engine| engine.validate_archives(guide, &mut emit, full_validation))
                .map_err(|error| format!("{error:#}"));
            report.component_validation(&validated_components, component);
            boundary(Stage::ComponentValidation, "Validating mod archives", true);
        }
        boundary(
            Stage::FomodConfiguration,
            "Checking FOMOD configuration",
            false,
        );
        let (warnings, issues) = match fresh_engine() {
            Ok(mut engine) => engine.validate_fomod_configuration(guide),
            Err(error) => (Vec::new(), vec![error]),
        };
        report.fomod_configuration(
            warnings,
            issues.iter().map(|issue| format!("{issue:#}")).collect(),
        );
        boundary(
            Stage::FomodConfiguration,
            "Checking FOMOD configuration",
            true,
        );
        // Without a dry run the stages above run no step, while plain `validate`
        // simulates every step and stops at the first failure. Once every stage has
        // passed, run that simulation too, so this report never passes a guide plain
        // `validate` refuses.
        if !dry_run && report.error_count == 0 {
            let outcome = fresh_engine()
                .map_err(|error| (None, error))
                .and_then(|engine| engine.simulate_steps(guide));
            if let Err((failed, error)) = outcome {
                let name = failed.and_then(|failed| {
                    validated_components
                        .iter()
                        .find(|component| std::ptr::eq(**component, failed))
                        .map(|component| component.name.as_str())
                });
                report.simulation_failure(name, format!("{error:#}"));
            }
        }
        if dry_run {
            boundary(
                Stage::DryRun,
                "Running instruction execution validation (dry-run)",
                false,
            );
            let issues = match fresh_engine() {
                Ok(engine) => engine.validate_dry_run(guide),
                Err(error) => vec![crate::validation::DryRunIssue::engine(
                    format!("{error:#}"),
                    None,
                )],
            };
            report.dry_run(issues);
            boundary(
                Stage::DryRun,
                "Running instruction execution validation (dry-run)",
                true,
            );
        }
        finish(report)
    }

    /// Plain `validate`'s step simulation for the report without a dry run: the
    /// remaining components in install order, stopping at the first failure, which
    /// names the component it stopped in (none for an ordering error).
    fn simulate_steps(
        mut self,
        guide: &Guide,
    ) -> std::result::Result<(), (Option<&Component>, anyhow::Error)> {
        let ordered = self
            .remaining_ordered(guide)
            .map_err(|error| (None, error))?;
        self.load_selection(guide);
        for component in ordered {
            self.run_selected(&[component], &mut |_| {}, None)
                .map_err(|error| (Some(component), error))?;
        }
        Ok(())
    }

    fn validate_dry_run(mut self, guide: &Guide) -> Vec<crate::validation::DryRunIssue> {
        if let Err(error) = recovery::ensure_clean(&self.settings.roots)
            .and_then(|_| self.verify_completion_for_backend(guide, self.completed.len()))
        {
            return vec![crate::validation::DryRunIssue::engine(
                format!("{error:#}"),
                None,
            )];
        }
        let ordered = match guide.ordered() {
            Ok(ordered) => ordered,
            Err(error) => {
                return vec![crate::validation::DryRunIssue::engine(
                    format!("{error:#}"),
                    None,
                )];
            }
        };
        self.selected = selected_guid_keys(guide);
        self.selected_names = guide
            .components
            .iter()
            .filter(|component| component.is_selected)
            .map(|component| component.name.clone())
            .collect();
        let mut issues = Vec::new();
        if let Err(error) = self.prepare_k2(guide, None, &mut |_| {}) {
            return vec![crate::validation::DryRunIssue::engine(
                format!("{error:#}"),
                None,
            )];
        }
        for component in ordered {
            if self
                .completed
                .contains(&crate::guid::key_ascii(&component.guid))
            {
                continue;
            }
            self.validation_target = Some((component.name.clone(), component.guid.clone(), None));
            let component_issue_start = issues.len();
            if component.instructions.is_empty() {
                issues.push(crate::validation::DryRunIssue::engine(
                    format!(
                        "{} has no executable instructions; review the guide",
                        component.name
                    ),
                    self.validation_target.clone(),
                ));
                continue;
            }
            if let Err(error) = self.check_component(component).and_then(|_| {
                crate::archive_generation::reviewed_manual::verify_runtime(
                    component,
                    &self.settings.roots.mods,
                    &self.settings.archive,
                    &self.settings.cancelled,
                )
            }) {
                issues.push(crate::validation::DryRunIssue::engine(
                    format!("{error:#}"),
                    self.validation_target.clone(),
                ));
                continue;
            }
            for (index, instruction) in component.instructions.iter().enumerate() {
                self.validation_target = Some((
                    component.name.clone(),
                    component.guid.clone(),
                    Some(index + 1),
                ));
                if !self.instruction_applies(instruction) {
                    continue;
                }
                let result = self
                    .check_cancelled()
                    .and_then(|_| self.execute_indexed(component, instruction, index, &mut |_| {}))
                    .with_context(|| {
                        format!(
                            "{} / step {} ({})",
                            component.name,
                            index + 1,
                            instruction.action
                        )
                    });
                issues.append(&mut self.validation_warnings);
                if let Err(error) = result {
                    if error.is::<MissingSourceFiles>() {
                        // Keep successful virtual effects, but replace this component's
                        // provisional warnings with its single component-level outcome.
                        issues.truncate(component_issue_start);
                        issues.push(crate::validation::DryRunIssue::skipped(component));
                        break;
                    }
                    // A chosen option's steps retarget validation at the option; C# reports
                    // the failure against the component and its step.
                    self.validation_target = Some((
                        component.name.clone(),
                        component.guid.clone(),
                        Some(index + 1),
                    ));
                    let message = format!("{error:#}");
                    let mut issue = crate::validation::DryRunIssue::engine(
                        message.clone(),
                        self.validation_target.clone(),
                    );
                    if let Some(missing) = error.downcast_ref::<MissingSource>() {
                        issue.affected_path = Some(missing.0.clone());
                    }
                    issues.push(issue);
                    if self.settings.cancelled.load(Ordering::Relaxed) {
                        return issues;
                    }
                    break;
                }
            }
        }
        issues
    }

    /// Read-only archive/destination checks; never execute installation instructions.
    /// `full_validation` is the full pipeline, whose Environment stage runs first.
    fn validate_archives(
        mut self,
        guide: &Guide,
        emit: &mut impl FnMut(Event),
        full_validation: bool,
    ) -> Result<Vec<crate::validation::ArchiveOutcome>> {
        recovery::ensure_clean(&self.settings.roots)?;
        self.verify_completion_for_backend(guide, self.completed.len())?;
        self.prepare_k2(guide, None, emit)?;
        self.selected = selected_guid_keys(guide);
        self.selected.extend(self.completed.iter().cloned());
        let mut outcomes = Vec::new();
        for component in guide.ordered()?.into_iter().filter(|component| {
            !self
                .completed
                .contains(&crate::guid::key_ascii(&component.guid))
        }) {
            // Missing archives and Destination errors are one error per step, as
            // the reference lists them; any other failure stops this component's
            // checks with one error. Warnings show only when there is no error.
            let outcome = match self.validate_component_archives(component, full_validation) {
                Ok((errors, warnings)) if errors.is_empty() => Ok(warnings),
                Ok((errors, _)) => Err(errors
                    .into_iter()
                    .map(|error| format!("{}: {error}", component.name))
                    .collect()),
                Err(error) => Err(vec![format!(
                    "{:#}",
                    error.context(format!(
                        "{}: archive/destination validation",
                        component.name
                    ))
                )]),
            };
            emit(Event {
                component: component.name.clone(),
                step: 0,
                message: "Archive and destination checks completed".into(),
            });
            outcomes.push(outcome);
        }
        Ok(outcomes)
    }

    /// Returns the reference's per-step errors, if any: `Missing Required Archives`,
    /// or else `Destination cannot be found!`, `'Destination' key cannot be used
    /// with this action` and the Patcher Destination error; and its warnings (an
    /// empty Patcher Destination). Other failures are errors.
    ///
    /// In the full pipeline C#'s Environment stage has already run these checks with
    /// AttemptFixes and created each missing Destination folder it could, so this
    /// stage finds them. Rust creates nothing while validating; it leaves out a
    /// missing Copy, Move or CleanList folder that could be created, since executing
    /// the step creates it (or, for CleanList, finds nothing to delete).
    fn validate_component_archives(
        &self,
        component: &Component,
        full_validation: bool,
    ) -> Result<(Vec<String>, Vec<String>)> {
        self.check_cancelled()?;
        let instructions = Self::archive_check_instructions(component, &self.selected);
        let ArchiveMembers {
            members,
            has_archives,
            unknown,
            mut missing,
        } = self.archive_members(&instructions)?;
        // C# reports an own Extract with no Source (`Missing Required Archives: []`)
        // only when the component has no archive; otherwise execution refuses it as
        // a missing source, as C#'s install does.
        missing.retain(|instruction| {
            !instruction.source.is_empty()
                || (!has_archives && is_top_level(component, instruction))
        });
        if !missing.is_empty() {
            // C# `ComponentValidation.VerifyExtractPaths`: when none of the component's
            // archives exists, each top-level Extract is one error naming its Sources,
            // and the other checks are skipped. Rust also refuses an option-only or a
            // partly missing Extract there (fail closed), where C# reports nothing.
            if !has_archives
                && missing
                    .iter()
                    .any(|instruction| is_top_level(component, instruction))
            {
                missing.retain(|instruction| is_top_level(component, instruction));
            }
            let errors = missing
                .into_iter()
                .map(|instruction| {
                    format!(
                        "Missing Required Archives: [{}]",
                        instruction.source.join(",")
                    )
                })
                .collect();
            return Ok((errors, Vec::new()));
        }
        // C# `ParseDestinationWithAction` reports each step whose Destination folder is
        // missing, or that has a Destination its action cannot use, and goes on; any
        // other failure still ends this component's checks.
        let mut step_errors = Vec::new();
        let mut warnings = Vec::new();
        for (instruction, _) in instructions {
            self.check_cancelled()?;
            match instruction.action.as_str() {
                "ExtractTo" => {
                    let source = self.extension_source_path(instruction)?;
                    self.extraction_target(&source, instruction)?;
                }
                "CopyFile" => {
                    self.copy_file_destination(instruction)?;
                }
                "K1Widescreen" => {
                    crate::k1_widescreen_recipe::inspect_role(component)?
                        .context("Unbound K1 native action")?;
                    ensure!(
                        instruction.destination == "<<kotorDirectory>>",
                        "K1 action requires the compiled game destination"
                    );
                    self.path(&instruction.destination, false)?;
                }
                "Copy" | "Move" | "CleanList" | "DelDuplicate"
                    if instruction.destination.is_empty() =>
                {
                    step_errors.push("Destination cannot be found! Got ''".to_owned());
                }
                "Copy" | "Move" | "CleanList" | "DelDuplicate" => {
                    let dest = self.path(&instruction.destination, false)?;
                    let missing = !self.directories.contains_key(&self.path_policy.key(&dest));
                    // The full pipeline's C# Environment stage has created this folder.
                    let created = full_validation
                        && instruction.action != "DelDuplicate"
                        && self.folder_creatable(&dest);
                    // C# PathValidator.IsValidPath refuses these parts.
                    if invalid_destination(&instruction.destination) || missing && !created {
                        step_errors.push(format!(
                            "Destination cannot be found! Got '{}'",
                            self.shown_destination(&dest)
                        ));
                    }
                }
                "Rename" if !instruction.destination.starts_with("<<") => {
                    rename_file_name(&instruction.destination)?;
                }
                // This stage also checks unselected options' steps, which C# never
                // runs; a placeholder Rename Destination fails where its step runs
                // (`rename_file_name`), as the C# install does.
                "Rename" => {
                    self.path(&instruction.destination, false)?;
                }
                // C# warns about an empty Patcher Destination and reports any other
                // than the game folder's placeholder, then sets it (AttemptFixes). In
                // the full pipeline its Environment stage has already set it, so
                // only the basic report shows them. Rust never uses it (the patcher
                // runs on the game directory); the step refuses an unsafe one. The
                // placeholder in another case is not found, in both (fail closed).
                "Patcher" if instruction.destination.is_empty() => {
                    if !full_validation {
                        warnings.push(
                            "Destination must be <<gameDirectory>> with 'Patcher' action, \
                             setting it now automatically."
                                .to_owned(),
                        );
                    }
                }
                "Patcher" if game_placeholder(&instruction.destination) => {
                    self.path(&instruction.destination, false)?;
                }
                "Patcher" if full_validation => {}
                "Patcher" => step_errors.push(format!(
                    "'Destination' key must be either null or string literal \
                     '<<gameDirectory>>' (legacy: '<<kotorDirectory>>') for this action. \
                     Got '{}'",
                    instruction.destination
                )),
                // C# reports the Destination, then clears it (AttemptFixes). In the
                // full pipeline its Environment stage has already cleared it, so only
                // the basic report fails. Rust never uses it (`extraction_destination`).
                "Extract" | "Choose" | "Delete"
                    if !full_validation && !instruction.destination.is_empty() =>
                {
                    step_errors.push(format!(
                        "'Destination' key cannot be used with this action. Got '{}'",
                        instruction.destination
                    ));
                }
                "Extract" | "Choose" | "Delete" | "Execute" | "Run" => {}
                other => bail!("Unsupported action {other}; refusing to skip it"),
            }
            if has_archives {
                self.check_archive_sources(component, instruction, |prefix, pattern| {
                    let found = members
                        .iter()
                        .any(|member| self.source_matches(prefix, pattern, member));
                    Ok((found || !unknown).then_some(found))
                })?;
            }
        }
        Ok((step_errors, warnings))
    }

    /// The steps C# `ComponentValidation` checks against the component's archives:
    /// the component's and every immediate option's, selected or not, whose
    /// instruction conditions are met, each with whether it runs (the component's
    /// own, or a chosen option's; every step when a Choose names an unknown option,
    /// which execution refuses).
    pub(crate) fn archive_check_instructions<'a>(
        component: &'a Component,
        selected: &BTreeSet<crate::guid::Identity>,
    ) -> Vec<(&'a Instruction, bool)> {
        let mut chosen = Some(Vec::new());
        for instruction in &component.instructions {
            if instruction.action == "Choose" && applies_with(selected, instruction) {
                match (Self::chosen_options(component, instruction), &mut chosen) {
                    (Ok(options), Some(chosen)) => chosen.extend(options),
                    _ => chosen = None,
                }
            }
        }
        let runs = |option: &Component| {
            chosen
                .as_ref()
                .is_none_or(|chosen| chosen.iter().any(|c| std::ptr::eq(*c, option)))
        };
        component
            .instructions
            .iter()
            .map(|instruction| (instruction, true))
            .chain(component.options.iter().flat_map(|option| {
                let runs = runs(option);
                option
                    .instructions
                    .iter()
                    .map(move |instruction| (instruction, runs))
            }))
            .filter(|(instruction, _)| applies_with(selected, instruction))
            .collect()
    }

    /// Every file the given Extract steps would extract (keys of their paths in the
    /// folder named after each archive), whether any of their archives exists, and
    /// the Extract steps with no Source or with a Source that names no file. Lists
    /// the archives without extracting them. An archive of a step that runs must be
    /// listable (its Extract fails otherwise); one only an option that is not chosen
    /// extracts is skipped when it cannot be listed (`unknown`), as C# opens it only
    /// when a Source needs it.
    fn archive_members<'a>(
        &self,
        instructions: &[(&'a Instruction, bool)],
    ) -> Result<ArchiveMembers<'a>> {
        let mut found = ArchiveMembers {
            members: BTreeSet::new(),
            has_archives: false,
            unknown: false,
            missing: Vec::new(),
        };
        for &(instruction, runs) in instructions {
            self.check_cancelled()?;
            if !matches!(instruction.action.as_str(), "Extract" | "ExtractTo") {
                continue;
            }
            // An Extract with no Source names no archive to inspect.
            if instruction.source.is_empty() {
                found.missing.push(instruction);
                continue;
            }
            for source in &instruction.source {
                if self
                    .extraction_sources(instruction, std::slice::from_ref(source), true)?
                    .is_empty()
                {
                    found.missing.push(instruction);
                    break;
                }
            }
            for source in self.extraction_sources(instruction, &instruction.source, true)? {
                found.has_archives = true;
                let dest = self.extraction_target(&source, instruction)?;
                if !runs {
                    match self.listed_members(&source, &dest)? {
                        Some(members) => found.members.extend(members),
                        None => found.unknown = true,
                    }
                    continue;
                }
                self.settings.roots.check(&dest)?;
                ensure!(
                    !self.files.contains_key(&self.path_policy.key(&dest)),
                    "File blocks extraction destination: {}",
                    dest.display()
                );
                let (entries, _) = archive::list_original_with_size(
                    self.files[&self.path_policy.key(&source)].1.path()?,
                    &source,
                    &self.settings.archive,
                    &self.settings.cancelled,
                )
                .with_context(|| format!("Cannot inspect archive {}", source.display()))?;
                for entry in entries.into_iter().filter(|entry| !entry.is_directory) {
                    let path = dest.join(entry.path);
                    self.settings.roots.check(&path)?;
                    found.members.insert(self.path_policy.key(&path));
                }
            }
        }
        Ok(found)
    }

    /// C# `ComponentValidation.VerifyExtractPaths`, once the component has an archive:
    /// each Source in the mod folder must name a file (or a folder holding one) that
    /// the component's archives extract, or fail with `Failed to find '<Source>' in
    /// any archives`. Game Sources are not checked; a Choose or Extract has no such
    /// Source and a DelDuplicate's Sources are extensions. C# skips the check for a
    /// component named "Improved AI" (`ComponentValidation.cs:461-464`).
    /// `found(prefix, pattern)` says whether the archives hold a matching member;
    /// `None` is not known (an archive could not be listed), which passes.
    fn check_archive_sources(
        &self,
        component: &Component,
        instruction: &Instruction,
        mut found: impl FnMut(Option<&str>, &glob::Pattern) -> Result<Option<bool>>,
    ) -> Result<()> {
        if matches!(
            instruction.action.as_str(),
            "Choose" | "DelDuplicate" | "Extract" | "ExtractTo"
        ) || crate::unicode_case::ordinal_eq(&component.name, "Improved AI")
        {
            return Ok(());
        }
        for source in &instruction.source {
            let (path, pattern) = self.source_pattern(source)?;
            if path.starts_with(&self.settings.roots.game) {
                continue;
            }
            let prefix = self.source_prefix(&path);
            ensure!(
                found(prefix.as_deref(), &pattern)? != Some(false),
                "Failed to find '{source}' in any archives"
            );
        }
        Ok(())
    }

    /// The members one archive extracts (keys of their paths in the folder named
    /// after it), or `None` when Rust cannot list it (a corrupt archive, or one its
    /// admission rules refuse, such as a link or a case-duplicate entry, which C#
    /// opens). Only cancellation is an error.
    fn listed_members(&self, archive: &Path, dest: &Path) -> Result<Option<BTreeSet<String>>> {
        let listed = (|| -> Result<BTreeSet<String>> {
            let (entries, _) = archive::list_original_with_size(
                self.files[&self.path_policy.key(archive)].1.path()?,
                archive,
                &self.settings.archive,
                &self.settings.cancelled,
            )?;
            let mut members = BTreeSet::new();
            for entry in entries.into_iter().filter(|entry| !entry.is_directory) {
                let path = dest.join(entry.path);
                self.settings.roots.check(&path)?;
                members.insert(self.path_policy.key(&path));
            }
            Ok(members)
        })();
        self.check_cancelled()?;
        Ok(listed.ok())
    }

    /// Whether `Directory.CreateDirectory` could create this missing folder: no file
    /// stands at it or at any folder above it.
    pub(super) fn folder_creatable(&self, dest: &Path) -> bool {
        dest.ancestors()
            .all(|folder| !self.files.contains_key(&self.path_policy.key(folder)))
    }

    /// The Destination folder as C# prints it: the full path, with the folders that
    /// exist in their on-disk spelling (C# `GetCaseSensitivePath`).
    fn shown_destination(&self, dest: &Path) -> String {
        dest.ancestors()
            .find_map(|folder| {
                let on_disk = self.directories.get(&self.path_policy.key(folder))?;
                let rest = dest.strip_prefix(folder).ok()?;
                // `join("")` would add a trailing separator, which C# trims.
                Some(if rest.as_os_str().is_empty() {
                    on_disk.clone()
                } else {
                    on_disk.join(rest)
                })
            })
            .unwrap_or_else(|| dest.to_path_buf())
            .display()
            .to_string()
    }

    /// The gate's soft warnings and its issues; no issue means the gate passed. Like
    /// C# FomodConfigurationGate, every in-gate FOMOD issue is collected in gate order
    /// with the warnings; an abort (cancellation, an unsafe path, a guide error) ends
    /// the list. Issues with identical text (one archive shared by components) are kept once.
    fn validate_fomod_configuration(&mut self, guide: &Guide) -> (Vec<String>, Vec<anyhow::Error>) {
        let mut warnings = crate::fomod::WarningCollector::default();
        let mut issues = Vec::new();
        if let Err(error) = self.check_fomod_configuration(guide, &mut warnings, &mut issues) {
            issues.push(error);
        }
        let mut seen = BTreeSet::new();
        issues.retain(|issue| seen.insert(format!("{issue:#}")));
        (warnings.finish(), issues)
    }

    /// Gates the selected components and, as C# does, their hard dependencies.
    /// Collects warnings for configured registered archives that no selected Extract
    /// instruction installs, or whose installer maps no files for any choice (C#'s
    /// "configured without archive-scoped instructions"): configuration installs nothing.
    /// Mapper fallbacks of each checked installer are logged once per archive, as C#
    /// logs them, outside the report. Reads archives into scratch only; never writes
    /// the game or mod trees.
    fn check_fomod_configuration(
        &mut self,
        guide: &Guide,
        warnings: &mut crate::fomod::WarningCollector,
        issues: &mut Vec<anyhow::Error>,
    ) -> Result<()> {
        self.prepare_k2(guide, None, &mut |_| {})?;
        fn configured_choices(
            component: &Component,
            filename: &str,
            module: &crate::fomod::ArchiveModule,
        ) -> Result<()> {
            let choices = crate::fomod::required_saved_choices(component, filename)?;
            crate::fomod::current_archive_choices(module, &choices, filename)
                .with_context(|| crate::fomod::stale_choices_context(filename))?;
            Ok(())
        }

        // C# gates registered download artifacts even when no Extract instruction names them.
        // A previously recorded prompt state makes a missing artifact fail closed.
        self.selected = selected_guid_keys(guide);
        self.selected.extend(self.completed.iter().cloned());
        // FOMOD findings come first, as C# FomodConfigurationGate reports them
        // whatever the selection. Rust's stricter selection, restriction and order
        // checks still fail the gate afterwards (C# only warns for a dependency).
        let ordered = guide.ordered();
        let seeds: Vec<&Component> = match &ordered {
            Ok(ordered) => ordered.clone(),
            Err(_) => guide.components.iter().filter(|c| c.is_selected).collect(),
        };
        let mut scope = Vec::new();
        let mut visited = BTreeSet::new();
        let mut queue = std::collections::VecDeque::new();
        for component in seeds {
            let key = crate::guid::key_ascii(&component.guid);
            if self.completed.contains(&key) {
                continue;
            }
            visited.insert(key);
            queue.push_back(component);
            self.collect_components(component, &mut scope, false)?;
        }
        // C# ExpandWithHardDependencies: hard dependencies, selected or not, are in
        // scope transitively. An unselected one only has its registered archives
        // gated (the C# gate checks nothing else); unknown GUIDs are ignored.
        let mut dependencies = Vec::new();
        while let Some(component) = queue.pop_front() {
            for required in &component.dependencies {
                let key = crate::guid::key_ascii(required);
                if self.completed.contains(&key) || visited.contains(&key) {
                    continue;
                }
                if let Some(dependency) = guide
                    .components
                    .iter()
                    .find(|c| crate::guid::key_ascii(&c.guid) == key)
                {
                    visited.insert(key);
                    dependencies.push(dependency);
                    queue.push_back(dependency);
                }
            }
        }
        // Registered archives with valid choices, by path: filename and registrants.
        let mut configured = BTreeMap::<String, (String, Vec<String>)>::new();
        // (archive path, component) pairs already checked by the registered pass.
        let mut checked = BTreeSet::new();
        // Each archive path is inspected once per gate, whichever component names it.
        let mut inspected = BTreeMap::<String, Option<crate::fomod::ArchiveModule>>::new();
        let mut routes = BTreeSet::new();
        // Checked FOMOD archive paths whose mapper fallbacks were already logged.
        let mut logged = BTreeSet::new();
        for component in scope.iter().chain(&dependencies) {
            let mut registered = BTreeSet::new();
            for resource in component.resource_registry.values() {
                let Some(files) = resource
                    .get("Files")
                    .or_else(|| resource.get("files"))
                    .and_then(serde_json::Value::as_object)
                else {
                    continue;
                };
                for name in files.keys() {
                    if !is_archive(name) || !registered.insert(crate::fomod::fold_case(name)) {
                        continue;
                    }
                    // A registered archive name is literal; `[`/`]` are ordinary characters.
                    let relative_name =
                        crate::paths::literal_relative(name).with_context(|| {
                            format!("Registered FOMOD archive path is unsafe: {name}")
                        })?;
                    let path = self.settings.roots.mods.join(&relative_name);
                    let filename = relative_name
                        .file_name()
                        .and_then(|name| name.to_str())
                        .context("Registered FOMOD archive filename is invalid")?;
                    let archive_key = self.path_policy.key(&path);
                    if !self.files.contains_key(&archive_key) {
                        if crate::fomod::prompt_status(component, filename).is_some() {
                            issues.push(anyhow::anyhow!(
                                "Registered FOMOD archive '{filename}' is missing from the mod directory after configuration state was recorded"
                            ));
                            continue;
                        }
                        // C#'s soft warning, attributed per component like its report.
                        warnings.push(format!(
                            "{}: Registered archive '{}' is not on disk under the mod directory. Re-download the archive (Fetch Downloads), then configure the FOMOD installer before validate/install.",
                            crate::fomod::warning_text(&component.name),
                            crate::fomod::warning_text(filename)
                        ));
                        continue;
                    }
                    checked.insert((self.path_policy.key(&path), component.guid.clone()));
                    let module = match inspected.entry(self.path_policy.key(&path)) {
                        btree_map::Entry::Occupied(entry) => entry.into_mut(),
                        btree_map::Entry::Vacant(entry) => match crate::fomod::inspect_listed(
                            &path,
                            &relative_name,
                            &self.settings.archive,
                            &self.settings.cancelled,
                        )
                        .with_context(|| {
                            format!("Registered archive '{filename}' cannot be inspected")
                        }) {
                            Ok(module) => entry.insert(module),
                            // C# GateIssue ArchiveUnreadable; cancellation still aborts.
                            Err(error) => {
                                self.gate_issue(issues, error)?;
                                continue;
                            }
                        },
                    };
                    if let Some(module) = module {
                        if let Err(error) = configured_choices(component, filename, module) {
                            issues.push(error);
                            continue;
                        }
                        // C# FomodConfigurationGate R1, per component: a configured
                        // archive whose installer maps no archive-scoped instruction.
                        if crate::fomod::prompt_status(component, filename).as_deref()
                            == Some("configured")
                            && !module.config.maps_any_file()
                        {
                            warnings.push(format!(
                                "{}: FOMOD archive '{}' is marked configured but has no matching archive-scoped instructions. Its installer maps no files for any choice, so this configuration installs nothing from the archive.",
                                crate::fomod::warning_text(&component.name),
                                crate::fomod::warning_text(filename)
                            ));
                        }
                        if logged.insert(self.path_policy.key(&path)) {
                            for warning in module.config.fallback_warnings() {
                                warnings.push(format!(
                                    "FOMOD archive '{}': {warning}",
                                    crate::fomod::warning_text(filename)
                                ));
                            }
                        }
                        configured
                            .entry(self.path_policy.key(&path))
                            .or_insert_with(|| (filename.to_owned(), Vec::new()))
                            .1
                            .push(component.name.clone());
                    }
                }
            }
        }
        for component in &scope {
            for instruction in &component.instructions {
                if !matches!(instruction.action.as_str(), "Extract" | "ExtractTo")
                    || !self.instruction_applies(instruction)
                {
                    continue;
                }
                // Missing generic Extract inputs belong to archive validation and
                // dry-run availability, not the independent FOMOD state gate.
                if instruction.source.is_empty() {
                    continue;
                }
                for source in self.extraction_sources(instruction, &instruction.source, true)? {
                    // Any applying Extract of this path is an install route, FOMOD or not.
                    routes.insert(self.path_policy.key(&source));
                    if checked.contains(&(self.path_policy.key(&source), component.guid.clone())) {
                        continue;
                    }
                    let module = match inspected.entry(self.path_policy.key(&source)) {
                        btree_map::Entry::Occupied(entry) => entry.into_mut(),
                        btree_map::Entry::Vacant(entry) => match crate::fomod::inspect_listed(
                            self.files[&self.path_policy.key(&source)].1.path()?,
                            &source,
                            &self.settings.archive,
                            &self.settings.cancelled,
                        ) {
                            Ok(module) => entry.insert(module),
                            Err(error) => {
                                self.gate_issue(issues, error)?;
                                continue;
                            }
                        },
                    };
                    let Some(module) = module else {
                        continue;
                    };
                    let filename = source
                        .file_name()
                        .and_then(|name| name.to_str())
                        .context("FOMOD archive filename is invalid")?;
                    if let Err(error) = configured_choices(component, filename, module) {
                        issues.push(error);
                        continue;
                    }
                    if logged.insert(self.path_policy.key(&source)) {
                        for warning in module.config.fallback_warnings() {
                            warnings.push(format!(
                                "FOMOD archive '{}': {warning}",
                                crate::fomod::warning_text(filename)
                            ));
                        }
                    }
                }
            }
        }
        // Rust keeps choices rather than generated instructions, so it also warns when
        // no Extract route installs a configured archive (no C# counterpart).
        // One warning per archive, naming every registering component.
        for warning in configured
            .into_iter()
            .filter(|(path, _)| !routes.contains(path))
            .map(|(_, (filename, names))| {
                let omitted = names.len().saturating_sub(8);
                let names = names
                    .iter()
                    .take(8)
                    .map(|name| format!("'{}'", crate::fomod::warning_text(name)))
                    .collect::<Vec<_>>()
                    .join(", ");
                let extra = if omitted > 0 { format!(" and {omitted} other components") } else { String::new() };
                let filename = crate::fomod::warning_text(&filename);
                format!(
                    "FOMOD archive '{filename}' has valid choices, but no selected Extract instruction installs it; configuration alone installs no files. Registered by {names}{extra}."
                )
            })
        { warnings.push(warning); }
        // FOMOD issues fail the gate before Rust's stricter checks, as before.
        if !issues.is_empty() {
            return Ok(());
        }
        ordered?;
        for component in scope {
            self.check_component(component)?;
        }
        Ok(())
    }

    /// Analyze actual simulated writes without changing either installation tree.
    /// Failed instructions return an error rather than an incomplete success report.
    pub fn analyze_conflicts(mut self, guide: &Guide) -> Result<crate::conflicts::Report> {
        ensure!(
            self.path_policy.case_insensitive,
            "Conflict reports currently require case-insensitive path matching"
        );
        recovery::ensure_clean(&self.settings.roots)?;
        self.conflicts = Some(crate::conflicts::Tracker::default());
        self.run(guide, &mut |_| {})?;
        Ok(self.conflicts.take().unwrap().finish())
    }

    /// Collect a per-archive inspection failure as a gate issue, unless the run was
    /// cancelled: cancellation aborts the gate with that error.
    fn gate_issue(&self, issues: &mut Vec<anyhow::Error>, error: anyhow::Error) -> Result<()> {
        if self.settings.cancelled.load(Ordering::Relaxed) {
            return Err(error);
        }
        issues.push(error);
        Ok(())
    }
}
