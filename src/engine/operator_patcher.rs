//! Per-invocation CLI authority and diagnostics for operator-selected patchers.
use super::*;
use crate::patcher::{Invocation, standalone::CommandReceipt};

pub(super) fn check_program(program: &Path, roots: &Roots) -> Result<()> {
    let canonical = fs::canonicalize(program).context("Resolve operator patcher executable")?;
    ensure!(
        canonical == program
            && !canonical.starts_with(&roots.mods)
            && !canonical.starts_with(&roots.game)
            && !canonical.starts_with(recovery::state_dir(roots)),
        "Operator patcher executable must be outside the game, mod and recovery trees"
    );
    Ok(())
}

pub(super) struct HoloReceipt {
    pub(super) path: PathBuf,
    log: Result<String>,
}

impl HoloReceipt {
    pub(super) fn install_log(&self) -> Result<(PathBuf, String)> {
        match &self.log {
            Ok(text) => Ok((self.path.clone(), text.clone())),
            Err(error) => bail!("{error:#}"),
        }
    }
}

impl Engine {
    pub(super) fn has_operator_patcher(&self) -> bool {
        self.settings.operator_patcher
            && matches!(self.patcher_invocation, Some(Invocation::Native { .. }))
    }

    pub(super) fn has_operator_holo(&self) -> bool {
        self.has_operator_patcher() && self.settings.patcher_engine == PatcherEngine::HoloPatcher
    }

    pub(super) fn record_operator_holo(
        &self,
        receipt: &CommandReceipt,
        staged: &Path,
        writer_quiescent: bool,
        emit: &mut impl FnMut(Event),
    ) -> Result<HoloReceipt> {
        let redact = |text: &str| {
            [
                (staged, "<patcher-stage>"),
                (self.settings.roots.game.as_path(), "<game>"),
                (self.settings.roots.mods.as_path(), "<mods>"),
            ]
            .into_iter()
            .fold(text.to_owned(), |text, (path, name)| {
                text.replace(path.to_string_lossy().as_ref(), name)
            })
        };
        let stdout = redact(&receipt.stdout);
        let stderr = redact(&receipt.stderr);
        let mut source = None;
        let log = if writer_quiescent {
            read_patcher_install_log(staged).and_then(|file| {
                if let Some((_, text)) = file {
                    source = Some("file");
                    Ok(redact(&text))
                } else {
                    ensure!(
                        !stdout.trim().is_empty(),
                        "HoloPatcher produced neither a fresh install log file nor stdout"
                    );
                    source = Some("stdout");
                    ensure!(
                        stdout.lines().any(|line| {
                            let line = line.trim();
                            line.starts_with("[Info] Install completed: 0 errors,")
                                || (line.starts_with(
                                    "[Result] action=install status=success exit_code=0 ",
                                ) && line
                                    .split_ascii_whitespace()
                                    .any(|field| field == "failed=0")
                                    && line.ends_with(" errors=0"))
                        }),
                        "HoloPatcher stdout has no successful install summary"
                    );
                    ensure!(
                        patcher_log_error_lines(&stderr).is_empty(),
                        "HoloPatcher stderr reports errors"
                    );
                    Ok(stdout.clone())
                }
            })
        } else {
            Err(anyhow::anyhow!(
                "HoloPatcher install log requires verified process settlement"
            ))
        };
        let log = log.map_err(|error| anyhow::anyhow!("{}", redact(&format!("{error:#}"))));
        let path = recovery::state_dir(&self.settings.roots)
            .join(format!("holopatcher-{}.json", uuid::Uuid::new_v4()));
        recovery::atomic_write(
            &path,
            &serde_json::to_vec_pretty(&serde_json::json!({
                "schemaVersion": 1,
                "componentGuid": self.validation_target.as_ref().map(|(_, guid, _)| guid),
                "step": self.validation_target.as_ref().and_then(|(_, _, step)| *step),
                "checkpointOperationId": self.checkpoint_process.as_ref().map(|(_, operation)| &operation.operation_id),
                "exitCode": receipt.exit_code,
                "cancelled": receipt.cancelled,
                "failure": receipt.failure.as_deref().map(redact),
                "processGroupQuiescent": receipt.process_group_quiescent,
                "writerQuiescenceVerified": writer_quiescent,
                "noChildStarted": receipt.no_child_started,
                "stdout": stdout,
                "stderr": stderr,
                "installLogSource": source,
                "installLog": log.as_ref().ok(),
                "installLogError": log.as_ref().err().map(ToString::to_string),
            }))?,
        )?;
        crate::checkpoint::sync_recovery_directory(
            path.parent().context("Receipt has no directory")?,
        )?;
        emit(Event {
            component: "Patcher".into(),
            step: 0,
            message: format!("HoloPatcher receipt: {}", path.display()),
        });
        if !stderr.is_empty() {
            emit(Event {
                component: "Patcher".into(),
                step: 0,
                message: stderr,
            });
        }
        Ok(HoloReceipt { path, log })
    }
}
