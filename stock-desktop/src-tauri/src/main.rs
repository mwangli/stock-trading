// AI_GENERATE_START ----------

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::fs::{self, Metadata};
use std::io::Write;
use std::path::{Component, Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tauri::ipc::Channel;
use tauri::Manager;

const MAX_REQUEST_BYTES: usize = 1024 * 1024;
const MAX_RESPONSE_BYTES: usize = 8 * 1024 * 1024;
const PYTHON_PROBE: &str = r#"
import sys
sys.path[:] = [entry for entry in sys.path if entry]
import json
import platform
import re

mode = sys.argv[2]
report = {'pythonExecutable': sys.executable, 'pythonVersion': platform.python_version(), 'compatible': False, 'ready': False, 'missing': []}
try:
    import tomllib
except ImportError:
    report['missing'] = ['tomllib']
    print(json.dumps(report))
    raise SystemExit()
from pathlib import Path
project = tomllib.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))['project']
try:
    from packaging.requirements import Requirement
    from packaging.specifiers import SpecifierSet
except ImportError:
    Requirement = None


def numeric_matches(version, specifier):
    if not re.fullmatch(r'\d+(?:\.\d+)*', version):
        return False
    actual = tuple(map(int, version.split('.')))
    for clause in specifier.split(','):
        match = re.fullmatch(r'\s*(>=|<=|==|!=|>|<)\s*(\d+(?:\.\d+)*)\s*', clause)
        if not match:
            return False
        expected = tuple(map(int, match.group(2).split('.')))
        width = max(len(actual), len(expected))
        left = actual + (0,) * (width - len(actual))
        right = expected + (0,) * (width - len(expected))
        if not {'>=': left >= right, '<=': left <= right, '==': left == right, '!=': left != right, '>': left > right, '<': left < right}[match.group(1)]:
            return False
    return True


report['compatible'] = (SpecifierSet(project['requires-python']).contains(report['pythonVersion']) if Requirement else numeric_matches(report['pythonVersion'], project['requires-python']))
if not report['compatible']:
    print(json.dumps(report))
    raise SystemExit()
import importlib.metadata as metadata
import importlib.util
installed = {}


def distribution(name):
    key = re.sub(r'[-_.]+', '-', name).lower()
    if key not in installed:
        try:
            package = metadata.distribution(name)
            installed[key] = (package.version, package.requires or [])
        except metadata.PackageNotFoundError:
            installed[key] = None
    return installed[key]


def missing_for(value):
    missing = set()
    if Requirement is None:
        match = re.fullmatch(r'([A-Za-z0-9_.-]+)\s*(.*)', value)
        if not match:
            raise ValueError('Unsupported dependency declaration')
        package = distribution(match.group(1))
        if package is None or not numeric_matches(package[0], match.group(2)):
            missing.add(match.group(1))
        return missing
    pending = [Requirement(value)]
    selected = {}
    while pending:
        requirement = pending.pop()
        if requirement.marker and not requirement.marker.evaluate({'extra': ''}):
            continue
        name = re.sub(r'[-_.]+', '-', requirement.name).lower()
        package = distribution(requirement.name)
        if package is None:
            missing.add(requirement.name)
            continue
        version, children = package
        if version not in requirement.specifier:
            missing.add('{}（需要 {}，已有 {}）'.format(requirement.name, requirement.specifier, version))
        extras = selected.setdefault(name, set())
        if requirement.extras <= extras and '' in extras:
            continue
        extras.update({''} | set(requirement.extras))
        for child_value in children:
            child = Requirement(child_value)
            if child.marker and not any(child.marker.evaluate({'extra': extra}) for extra in extras):
                continue
            child.marker = None
            pending.append(child)
    return missing


requirements = project['dependencies']
if mode == 'environment':
    missing = set() if Requirement else {'packaging'}
    for value in requirements:
        missing.update(missing_for(value))
    report.update(ready=not missing, missing=sorted(missing))
    print(json.dumps(report, ensure_ascii=False))
else:
    capabilities = {'parquet': {'pyarrow'}, 'data-collect': {'baostock', 'pandas', 'pyarrow', 'pillow', 'typer'}, 'data-generate': {'pandas', 'pyarrow', 'typer'}, 'all': None}
    names = capabilities[mode]
    selected = [value for value in requirements if names is None or re.match(r'[A-Za-z0-9_.-]+', value).group().lower() in names]
    if names is not None and len(selected) != len(names):
        raise ValueError('Required dependency declaration is missing')
    print(json.dumps({'requirements': [value for value in selected if missing_for(value)], 'pipAvailable': importlib.util.find_spec('pip') is not None}))
"#;

#[derive(Clone)]
struct PythonEnvironment {
    project_dir: String,
    interpreter: Option<PathBuf>,
    report: Value,
}

struct ParquetScan {
    root: String,
    cancelled: Arc<AtomicBool>,
}

#[derive(Default)]
struct RuntimeState {
    environment: Mutex<Option<PythonEnvironment>>,
    installation: Mutex<()>,
    dependencies: Mutex<HashSet<(String, &'static str)>>,
    parquet_scan: Mutex<Option<ParquetScan>>,
    progress: Mutex<HashMap<String, HashMap<String, Value>>>,
}

fn update_progress(app: &tauri::AppHandle, project_dir: &str, kind: &'static str, mut value: Value) {
    value["kind"] = json!(kind);
    let state = app.state::<RuntimeState>();
    if let Ok(mut projects) = state.progress.lock() {
        projects.entry(project_dir.into()).or_default().insert(kind.into(), value);
    };
}

fn core_directory(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    let core = app.path().resource_dir()
        .map_err(|_| "无法定位应用资源，请重新安装桌面应用".to_string())?
        .join("core/stock-core");
    if !core.join("pyproject.toml").is_file()
        || !core.join("src/stock_trading/runtime/cli.py").is_file()
    {
        return Err("桌面核心命令包缺失，请重新安装桌面应用".into());
    }
    Ok(core)
}

fn python_command(executable: &Path) -> Command {
    let mut command = Command::new(executable);
    command
        .env_remove("PYTHONHOME")
        .env_remove("PYTHONPATH")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x0800_0000);
    }
    command
}

fn probe_result(executable: &Path, core: &Path, mode: &str) -> Result<Value, String> {
    let output = python_command(executable)
        .args(["-B", "-E", "-X", "utf8", "-c", PYTHON_PROBE])
        .arg(core.join("pyproject.toml"))
        .arg(mode)
        .current_dir(core)
        .output()
        .map_err(|_| "无法读取本机 Python 环境".to_string())?;
    if !output.status.success() || output.stdout.len() > MAX_RESPONSE_BYTES {
        return Err("Python 环境或依赖检查未完成，请重新检测".into());
    }
    serde_json::from_slice(&output.stdout).map_err(|_| "Python 环境检查未返回有效结果".into())
}

fn path_key(path: &Path) -> String {
    path.to_string_lossy().replace('/', "\\").to_lowercase()
}

fn add_candidate(candidates: &mut Vec<PathBuf>, path: PathBuf) {
    let store_alias = path.parent().and_then(Path::file_name)
        .is_some_and(|name| name.to_string_lossy().eq_ignore_ascii_case("WindowsApps"));
    if path.is_absolute() && !store_alias && path.is_file()
        && !candidates.iter().any(|candidate| path_key(candidate) == path_key(&path))
    {
        candidates.push(path);
    }
}

fn windows_output(bytes: &[u8]) -> String {
    if bytes.starts_with(&[0xff, 0xfe]) || bytes.contains(&0) {
        let content = if bytes.starts_with(&[0xff, 0xfe]) { &bytes[2..] } else { bytes };
        let units: Vec<u16> = content.chunks_exact(2).map(|pair| u16::from_le_bytes([pair[0], pair[1]])).collect();
        return String::from_utf16_lossy(&units);
    }
    if let Ok(content) = std::str::from_utf8(bytes) {
        return content.into();
    }
    #[cfg(windows)]
    {
        #[link(name = "kernel32")]
        unsafe extern "system" {
            fn MultiByteToWideChar(code_page: u32, flags: u32, source: *const u8, length: i32, target: *mut u16, capacity: i32) -> i32;
        }
        let length = bytes.len() as i32;
        let capacity = unsafe { MultiByteToWideChar(0, 0, bytes.as_ptr(), length, std::ptr::null_mut(), 0) };
        if capacity > 0 {
            let mut units = vec![0; capacity as usize];
            let written = unsafe { MultiByteToWideChar(0, 0, bytes.as_ptr(), length, units.as_mut_ptr(), capacity) };
            if written > 0 {
                return String::from_utf16_lossy(&units[..written as usize]);
            }
        }
    }
    String::from_utf8_lossy(bytes).into_owned()
}

fn registry_candidates(candidates: &mut Vec<PathBuf>, core: &Path) {
    let Some(root) = std::env::var_os("SystemRoot") else { return };
    let executable = PathBuf::from(root).join("System32/reg.exe");
    if !executable.is_absolute() || !executable.is_file() {
        return;
    }
    for hive in ["HKCU\\Software\\Python", "HKLM\\Software\\Python"] {
        for view in ["/reg:64", "/reg:32"] {
            let Ok(output) = python_command(&executable).args(["query", hive, "/s", view]).current_dir(core).output() else { continue };
            if !output.status.success() || output.stdout.len() > MAX_RESPONSE_BYTES {
                continue;
            }
            let mut install_key = false;
            for line in windows_output(&output.stdout).lines() {
                let line = line.trim();
                if line.starts_with("HKEY_") {
                    install_key = line.to_ascii_lowercase().ends_with("\\installpath");
                    continue;
                }
                let entry = line.split_once("REG_EXPAND_SZ").map(|entry| (entry, true))
                    .or_else(|| line.split_once("REG_SZ").map(|entry| (entry, false)));
                let Some(((name, value), expand)) = entry else { continue };
                let name = name.trim();
                let executable_path = name.eq_ignore_ascii_case("ExecutablePath");
                let install_path = name.eq_ignore_ascii_case("InstallPath") || (install_key && name.starts_with('('));
                if !executable_path && !install_path {
                    continue;
                }
                let value = value.trim().trim_matches('"');
                let expanded = if expand {
                    value.split('%').enumerate().map(|(index, part)| {
                        if index % 2 == 1 { std::env::var(part).unwrap_or_else(|_| format!("%{part}%")) } else { part.into() }
                    }).collect::<String>()
                } else {
                    value.into()
                };
                let path = PathBuf::from(expanded);
                add_candidate(candidates, if executable_path { path } else { path.join("python.exe") });
            }
        }
    }
}

fn python_requirement(core: &Path) -> Result<String, String> {
    let metadata = std::fs::read_to_string(core.join("pyproject.toml"))
        .map_err(|_| "无法读取核心 Python 版本声明".to_string())?;
    let mut project = false;
    for line in metadata.lines().map(str::trim) {
        if line.starts_with('[') {
            project = line == "[project]";
        } else if project {
            if let Some(value) = line.strip_prefix("requires-python").and_then(|value| value.trim_start().strip_prefix('=')) {
                let value = value.trim();
                if let Some(quote @ ('\'' | '"')) = value.chars().next() {
                    if let Some((required, _)) = value[1..].split_once(quote) {
                        return Ok(required.into());
                    }
                }
            }
        }
    }
    Err("核心命令包缺少 Python 版本声明".into())
}

fn environment_report(project_dir: &str, required: &str, interpreters: Vec<Value>) -> PythonEnvironment {
    let selected = interpreters.iter().find(|value| value["ready"] == true)
        .or_else(|| interpreters.iter().find(|value| value["compatible"] == true))
        .cloned().unwrap_or_else(|| json!({"pythonExecutable": null, "pythonVersion": null, "ready": false, "missing": []}));
    let interpreter = selected["pythonExecutable"].as_str().map(PathBuf::from);
    let message = if selected["ready"] == true {
        "已自动选择本机 Python 与研究依赖".into()
    } else if interpreter.is_some() {
        "已自动选择兼容 Python，执行时按需将缺少依赖安装到该环境的默认库".into()
    } else {
        format!("未找到满足 {required} 的本机 Python，请安装兼容解释器后重新检测；应用不会下载解释器")
    };
    PythonEnvironment {
        project_dir: project_dir.into(),
        report: json!({
            "available": interpreter.is_some(), "ready": selected["ready"],
            "pythonExecutable": selected["pythonExecutable"], "pythonVersion": selected["pythonVersion"],
            "missing": selected["missing"], "message": message,
            "requiredPython": required, "interpreters": interpreters
        }),
        interpreter,
    }
}

fn detect_python(app: &tauri::AppHandle, core: &Path, project_dir: &str) -> Result<PythonEnvironment, String> {
    update_progress(app, project_dir, "environment", json!({"status": "RUNNING", "label": "正在发现本机 Python 环境"}));
    let required = python_requirement(core)?;
    let mut candidates = Vec::new();
    add_candidate(&mut candidates, PathBuf::from(project_dir).join(".venv/Scripts/python.exe"));
    for name in ["VIRTUAL_ENV", "CONDA_PREFIX"] {
        if let Some(value) = std::env::var_os(name) {
            let root = PathBuf::from(value);
            add_candidate(&mut candidates, root.join("Scripts/python.exe"));
            add_candidate(&mut candidates, root.join("python.exe"));
        }
    }
    let mut launchers = Vec::new();
    let mut uv_paths = Vec::new();
    if let Some(value) = std::env::var_os("PATH") {
        for directory in std::env::split_paths(&value).filter(|path| path.is_absolute()) {
            for name in ["python.exe", "python3.exe"] {
                add_candidate(&mut candidates, directory.join(name));
            }
            add_candidate(&mut launchers, directory.join("py.exe"));
            add_candidate(&mut uv_paths, directory.join("uv.exe"));
        }
    }
    update_progress(app, project_dir, "environment", json!({"status": "RUNNING", "label": "正在读取系统登记与已有 Conda 环境"}));
    registry_candidates(&mut candidates, core);
    if let Some(profile) = std::env::var_os("USERPROFILE") {
        let path = PathBuf::from(profile).join(".conda/environments.txt");
        if let Ok(content) = std::fs::read_to_string(path) {
            for line in content.lines().map(str::trim).filter(|line| !line.is_empty() && !line.starts_with('#')) {
                let root = PathBuf::from(line);
                add_candidate(&mut candidates, root.join("python.exe"));
                add_candidate(&mut candidates, root.join("Scripts/python.exe"));
            }
        }
    }
    for launcher in launchers {
        // 只枚举已安装解释器，避免新版 py 按版本启动时自动下载.
        if let Ok(output) = python_command(&launcher).arg("-0p").current_dir(core).output() {
            if output.status.success() && output.stdout.len() <= MAX_RESPONSE_BYTES {
                for line in windows_output(&output.stdout).lines() {
                    let Some((prefix, suffix)) = line.split_once(":\\") else { continue };
                    let Some(drive) = prefix.chars().last().filter(char::is_ascii_alphabetic) else { continue };
                    add_candidate(&mut candidates, PathBuf::from(format!("{drive}:\\{}", suffix.trim().trim_end_matches('"'))));
                }
            }
        }
    }
    update_progress(app, project_dir, "environment", json!({"status": "RUNNING", "label": "正在查询 uv 已安装的解释器"}));
    for uv in uv_paths {
        let output = python_command(&uv)
            .args(["python", "list", "--only-installed", "--output-format", "json", "--no-python-downloads", "--offline", "--no-config"])
            .current_dir(core).output();
        if let Ok(output) = output {
            if output.status.success() && output.stdout.len() <= MAX_RESPONSE_BYTES {
                if let Ok(values) = serde_json::from_slice::<Vec<Value>>(&output.stdout) {
                    for value in values {
                        if let Some(path) = value["path"].as_str() {
                            add_candidate(&mut candidates, PathBuf::from(path));
                        }
                    }
                }
            }
        }
    }
    let total = candidates.len();
    let mut interpreters = Vec::new();
    let mut detected = HashSet::new();
    update_progress(app, project_dir, "environment", json!({"status": "RUNNING", "label": "正在检查候选解释器与依赖", "completed": 0, "total": total}));
    for (index, path) in candidates.into_iter().enumerate() {
        if let Ok(report) = probe_result(&path, core, "environment") {
            if let Some(executable) = report["pythonExecutable"].as_str().map(PathBuf::from) {
                if executable.is_absolute() && executable.is_file() && detected.insert(path_key(&executable)) {
                    interpreters.push(report);
                }
            }
        }
        update_progress(app, project_dir, "environment", json!({"status": "RUNNING", "label": "正在检查候选解释器与依赖", "completed": index + 1, "total": total}));
    }
    let environment = environment_report(project_dir, &required, interpreters);
    update_progress(app, project_dir, "environment", json!({"status": "SUCCEEDED", "label": "本机 Python 环境检测完成", "completed": total, "total": total}));
    Ok(environment)
}

fn resolve_python(app: &tauri::AppHandle, project_dir: &str, refresh: bool) -> Result<PythonEnvironment, String> {
    if !Path::new(project_dir).is_absolute() {
        return Err("请输入数据存储目录的绝对路径".into());
    }
    let state = app.state::<RuntimeState>();
    let _installation = if refresh {
        Some(state.installation.lock().map_err(|_| "无法重置依赖检查状态".to_string())?)
    } else {
        None
    };
    if refresh {
        state.dependencies.lock().map_err(|_| "无法重置依赖检查状态".to_string())?.clear();
    }
    let mut cache = state.environment.lock().map_err(|_| "Python 环境状态读取失败".to_string())?;
    if !refresh {
        if let Some(environment) = cache.as_ref().filter(|value| value.project_dir == project_dir) {
            return Ok(environment.clone());
        }
    }
    let environment = match detect_python(app, &core_directory(app)?, project_dir) {
        Ok(environment) => environment,
        Err(error) => {
            update_progress(app, project_dir, "environment", json!({"status": "FAILED", "label": "本机 Python 环境检测未完成"}));
            return Err(error);
        }
    };
    *cache = Some(environment.clone());
    Ok(environment)
}

fn dependency_capability(action: &str) -> Result<&'static str, String> {
    match action {
        "data-collect" => Ok("data-collect"),
        "data-generate" => Ok("data-generate"),
        "model-prepare" | "model-rank" | "model-train" | "model-backtests" | "model-stability"
            | "model-research-list" | "model-export" | "model-research" => Ok("all"),
        _ => Err("当前本地环境不支持此命令".into()),
    }
}

fn ensure_dependencies(app: &tauri::AppHandle, environment: &PythonEnvironment, capability: &'static str) -> Result<PythonEnvironment, String> {
    let project_dir = &environment.project_dir;
    let interpreter = environment.interpreter.as_ref().ok_or_else(|| "没有可用的兼容 Python 环境".to_string())?;
    let state = app.state::<RuntimeState>();
    let _installation = state.installation.lock().map_err(|_| "无法准备本机 Python 依赖".to_string())?;
    let dependency_key = (path_key(interpreter), capability);
    if state.dependencies.lock().map_err(|_| "无法读取依赖检查状态".to_string())?.contains(&dependency_key) {
        return Ok(environment.clone());
    }
    update_progress(app, project_dir, "dependencies", json!({"status": "RUNNING", "label": "正在检查本次操作所需依赖"}));
    let result = (|| {
        let core = core_directory(app)?;
        let plan = probe_result(interpreter, &core, capability)?;
        let requirements = plan["requirements"].as_array().ok_or_else(|| "所选 Python 已不可用，请重新检测环境".to_string())?
            .iter().map(|value| value.as_str().ok_or_else(|| "核心依赖声明无效".to_string())).collect::<Result<Vec<_>, _>>()?;
        if requirements.is_empty() {
            return Ok(environment.clone());
        }
        if plan["pipAvailable"] != true {
            update_progress(app, project_dir, "dependencies", json!({"status": "RUNNING", "label": "正在为当前 Python 准备 pip"}));
            let status = python_command(interpreter).args(["-P", "-X", "utf8", "-m", "ensurepip"])
                .current_dir(&core).stdout(Stdio::null()).stderr(Stdio::null()).status()
                .map_err(|_| "无法为当前 Python 准备 pip".to_string())?;
            if !status.success() {
                return Err("当前 Python 无法准备 pip，请检查环境与目录权限".into());
            }
        }
        update_progress(app, project_dir, "dependencies", json!({"status": "RUNNING", "label": "正在下载并安装本次操作缺少的依赖"}));
        let status = python_command(interpreter)
            .args(["-P", "-X", "utf8", "-m", "pip", "--disable-pip-version-check", "--no-input", "install", "--"])
            .args(&requirements).current_dir(&core).stdout(Stdio::null()).stderr(Stdio::null()).status()
            .map_err(|_| "无法启动当前 Python 的依赖安装".to_string())?;
        if !status.success() {
            return Err("依赖安装未完成，请检查网络、当前 Python 的 pip 与目录权限后重试".into());
        }
        update_progress(app, project_dir, "dependencies", json!({"status": "RUNNING", "label": "正在校验已安装依赖"}));
        let verified = probe_result(interpreter, &core, capability)?;
        if !verified["requirements"].as_array().is_some_and(Vec::is_empty) {
            return Err("安装后的依赖版本仍不满足核心声明，请检查当前 Python 环境".into());
        }
        let checked = probe_result(interpreter, &core, "environment")?;
        if checked["compatible"] != true {
            return Err("当前 Python 版本已不满足核心声明，请重新检测环境".into());
        }
        let mut interpreters = environment.report["interpreters"].as_array().cloned().unwrap_or_default();
        let key = path_key(interpreter);
        if let Some(index) = interpreters.iter().position(|value| value["pythonExecutable"].as_str().is_some_and(|path| path_key(Path::new(path)) == key)) {
            interpreters[index] = checked;
        } else {
            interpreters.push(checked);
        }
        let required = python_requirement(&core)?;
        let updated = environment_report(project_dir, &required, interpreters);
        let mut cache = state.environment.lock().map_err(|_| "无法更新 Python 环境状态".to_string())?;
        if cache.as_ref().is_some_and(|value| value.project_dir == *project_dir) {
            *cache = Some(updated.clone());
        }
        Ok(updated)
    })();
    if result.is_ok() {
        state.dependencies.lock().map_err(|_| "无法保存依赖检查状态".to_string())?.insert(dependency_key);
    }
    update_progress(app, project_dir, "dependencies", if result.is_ok() {
        json!({"status": "SUCCEEDED", "label": "本次操作所需依赖已就绪"})
    } else {
        json!({"status": "FAILED", "label": "依赖准备失败，本次操作尚未开始"})
    });
    result
}

fn invoke_core(
    app: &tauri::AppHandle,
    interpreter: PathBuf,
    core: PathBuf,
    project_dir: String,
    verb: &'static str,
    request: Option<Value>,
    run_id: Option<String>,
) -> Result<Value, String> {
    let home = PathBuf::from(&project_dir);
    if !home.is_absolute() {
        return Err("请输入数据存储目录的绝对路径".into());
    }
    std::fs::create_dir_all(&home)
        .map_err(|_| "无法创建数据目录，请检查磁盘是否存在及目录写入权限".to_string())?;
    if let Some(ref id) = run_id {
        let compact: String = id.chars().filter(|character| *character != '-').collect();
        if !matches!(id.len(), 32 | 36)
            || compact.len() != 32
            || !compact.chars().all(|character| character.is_ascii_hexdigit())
        {
            return Err("任务标识格式无效".into());
        }
    }
    let payload = request
        .map(|value| {
            if !value.is_object() {
                return Err("任务请求必须为 JSON 对象".to_string());
            }
            let content = serde_json::to_vec(&value)
                .map_err(|_| "无法编码任务请求".to_string())?;
            if content.len() > MAX_REQUEST_BYTES {
                return Err("任务请求过大".into());
            }
            Ok(content)
        })
        .transpose()?;
    let mut command = python_command(&interpreter);
    command
        .args(["-P", "-X", "utf8", "-m", "stock_trading.runtime.cli", "--home"])
        .arg(&home)
        .args(["--environment", "local", verb])
        .current_dir(&home)
        .env("PYTHONPATH", core.join("src"))
        .env("PYTHONIOENCODING", "utf-8")
        .stdin(if payload.is_some() { Stdio::piped() } else { Stdio::null() })
        .stderr(Stdio::null());
    if let Some(id) = run_id {
        command.args([if verb == "by-request" { "--request-id" } else { "--run-id" }, &id]);
    }
    let mut child = command.spawn()
        .map_err(|_| "无法启动已检测的 Python，请重新检测本机环境".to_string())?;
    if let Some(content) = payload {
        let written = match child.stdin.take() {
            Some(mut input) => input.write_all(&content),
            None => Err(std::io::Error::from(std::io::ErrorKind::BrokenPipe)),
        };
        if written.is_err() {
            let _ = child.kill();
            let _ = child.wait();
            return Err("无法向 Python 传送任务请求".into());
        }
    }
    let output = child.wait_with_output();
    let output = output.map_err(|_| "无法读取 Python 执行结果，请查看本地任务日志".to_string())?;
    if output.stdout.len() > MAX_RESPONSE_BYTES {
        return Err("Python 返回结果过大，请缩小查询范围".into());
    }
    if !output.status.success() {
        if let Ok(value) = serde_json::from_slice::<Value>(&output.stdout) {
            if let Some(message) = value.get("message").and_then(Value::as_str) {
                return Err(message.to_string());
            }
        }
        let code = output.status.code().map_or("中断".into(), |value| value.to_string());
        return Err(format!("Python 调用未完成（退出状态：{code}），请查看本地任务日志"));
    }
    serde_json::from_slice(&output.stdout)
        .map_err(|_| "Python 未返回单个 JSON 结果，请检查应用版本与本地日志".into())
}

async fn invoke_blocking(
    app: tauri::AppHandle,
    project_dir: String,
    verb: &'static str,
    request: Option<Value>,
    run_id: Option<String>,
) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let result = (|| {
            let mut environment = resolve_python(&app, &project_dir, false)?;
            if environment.interpreter.is_none() {
                return Err(environment.report["message"].as_str().unwrap_or("Python 环境不可用").to_string());
            }
            if verb == "submit" {
                let action = request.as_ref().and_then(|value| value["action"].as_str())
                    .ok_or_else(|| "任务请求缺少合法 action，任务尚未提交".to_string())?;
                let capability = dependency_capability(action)?;
                environment = ensure_dependencies(&app, &environment, capability)
                    .map_err(|error| format!("{error}；任务尚未提交"))?;
            } else if matches!(verb, "research-file-metadata" | "research-preview" | "research-index-build") {
                environment = ensure_dependencies(&app, &environment, "parquet")
                    .map_err(|error| format!("{error}；文件操作尚未开始"))?;
            }
            let interpreter = environment.interpreter.ok_or_else(|| "没有可用的兼容 Python 环境".to_string())?;
            invoke_core(&app, interpreter, core_directory(&app)?, project_dir.clone(), verb, request, run_id)
        })();
        result
    })
    .await
    .map_err(|_| "本地任务调用线程异常".to_string())?
}

#[tauri::command(rename_all = "camelCase")]
fn core_progress(app: tauri::AppHandle, project_dir: String) -> Result<Vec<Value>, String> {
    let state = app.state::<RuntimeState>();
    let projects = state.progress.lock().map_err(|_| "无法读取本地操作进度".to_string())?;
    Ok(projects.get(&project_dir).map(|values| {
        ["environment", "dependencies", "scan"].iter().filter_map(|kind| values.get(*kind).cloned()).collect()
    }).unwrap_or_default())
}

const SCAN_BATCH_FILES: usize = 256;
const SCAN_BATCH_BYTES: usize = 512 * 1024;
const SCAN_BATCH_INTERVAL: Duration = Duration::from_millis(200);

#[derive(Default)]
struct BrowseWarnings {
    messages: Vec<String>,
    omitted: usize,
}

impl BrowseWarnings {
    fn push(&mut self, message: String) {
        if self.messages.len() < 20 {
            self.messages.push(message);
        } else {
            self.omitted += 1;
        }
    }

    fn finish(mut self) -> Vec<String> {
        if self.omitted > 0 {
            self.messages.push(format!("另有 {} 项读取失败或已跳过", self.omitted));
        }
        self.messages
    }
}

fn is_reparse(metadata: &Metadata) -> bool {
    if metadata.file_type().is_symlink() {
        return true;
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        metadata.file_attributes() & 0x400 != 0
    }
    #[cfg(not(windows))]
    {
        false
    }
}

fn excluded_directory(name: &str) -> bool {
    if matches!(name, ".tmp" | ".sync-cache") {
        return true;
    }
    let Some(name) = name.strip_prefix('.') else { return false };
    [".sync-", ".previous-"].iter().any(|separator| {
        name.rsplit_once(*separator).is_some_and(|(prefix, suffix)| {
            !prefix.is_empty() && suffix.len() == 32
                && suffix.bytes().all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
        })
    })
}

fn relative_path(root: &Path, path: &Path) -> Result<String, String> {
    path.strip_prefix(root).ok().and_then(Path::to_str)
        .map(|value| value.replace('\\', "/"))
        .ok_or_else(|| "无法表示根目录内的相对路径".to_string())
}

fn browse_directory(project_dir: &str, directory: &str) -> Result<(PathBuf, PathBuf, String), String> {
    let home = Path::new(project_dir);
    if !home.is_absolute() {
        return Err("请输入数据存储目录的绝对路径".into());
    }
    let metadata = fs::symlink_metadata(home).map_err(|_| "无法读取数据存储目录".to_string())?;
    if !metadata.is_dir() || is_reparse(&metadata) {
        return Err("数据存储目录必须是普通目录，不能是链接或重解析点".into());
    }
    let root = fs::canonicalize(home).map_err(|_| "无法定位数据存储目录".to_string())?;
    let mut selected = root.clone();
    for component in Path::new(directory).components() {
        match component {
            Component::CurDir => {},
            Component::Normal(name) => {
                if name.to_str().is_some_and(excluded_directory) {
                    return Err("不能浏览内部临时目录".into());
                }
                selected.push(name);
                let metadata = fs::symlink_metadata(&selected)
                    .map_err(|_| "无法读取所选目录".to_string())?;
                if !metadata.is_dir() || is_reparse(&metadata) {
                    return Err("所选路径必须是根目录内的普通目录".into());
                }
            },
            _ => return Err("所选目录必须使用根目录内的相对路径".into()),
        }
    }
    let selected = fs::canonicalize(selected).map_err(|_| "无法定位所选目录".to_string())?;
    let relative = relative_path(&root, &selected)?;
    Ok((root, selected, relative))
}

fn unix_milliseconds(time: SystemTime) -> i64 {
    match time.duration_since(UNIX_EPOCH) {
        Ok(duration) => duration.as_millis() as i64,
        Err(error) => -(error.duration().as_millis() as i64),
    }
}

fn modified_nanoseconds(time: SystemTime) -> String {
    match time.duration_since(UNIX_EPOCH) {
        Ok(duration) => duration.as_nanos().to_string(),
        Err(error) => format!("-{}", error.duration().as_nanos()),
    }
}

enum BrowseEntry {
    Directory(PathBuf, String),
    File(Value),
}

fn browse_entry(root: &Path, entry: fs::DirEntry) -> Result<Option<BrowseEntry>, String> {
    let kind = entry.file_type().map_err(|_| "无法读取目录项类型".to_string())?;
    if kind.is_symlink() || (!kind.is_dir() && !kind.is_file()) {
        return Ok(None);
    }
    if kind.is_dir() && entry.file_name().to_str().is_some_and(excluded_directory) {
        return Ok(None);
    }
    let path = entry.path();
    if kind.is_file() && !path.extension().and_then(|value| value.to_str())
        .is_some_and(|value| value.eq_ignore_ascii_case("parquet")) {
        return Ok(None);
    }
    let relative = relative_path(root, &path)?;
    let metadata = entry.metadata().map_err(|_| format!("无法读取文件信息：{relative}"))?;
    if is_reparse(&metadata) {
        return Ok(None);
    }
    if metadata.is_dir() {
        return Ok(Some(BrowseEntry::Directory(path, relative)));
    }
    if !metadata.is_file() {
        return Ok(None);
    }
    let modified = metadata.modified().map_err(|_| format!("无法读取修改时间：{relative}"))?;
    Ok(Some(BrowseEntry::File(json!({
        "path": relative,
        "size": metadata.len(),
        "modified": unix_milliseconds(modified),
        "modifiedNs": modified_nanoseconds(modified),
        "rowCount": null,
        "categoryKey": "unread",
        "categoryLabel": "内部信息未读取",
        "error": null
    }))))
}

#[tauri::command(rename_all = "camelCase")]
async fn core_list_directory(project_dir: String, directory: String) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let (root, selected, directory) = browse_directory(&project_dir, &directory)?;
        let entries = fs::read_dir(selected).map_err(|_| "无法列出所选目录".to_string())?;
        let mut directories = Vec::new();
        let mut files = Vec::new();
        let mut warnings = BrowseWarnings::default();
        for entry in entries {
            match entry.map_err(|_| "无法读取目录项".to_string()).and_then(|entry| browse_entry(&root, entry)) {
                Ok(Some(BrowseEntry::Directory(_, path))) => directories.push(path),
                Ok(Some(BrowseEntry::File(file))) => files.push(file),
                Ok(None) => {},
                Err(message) => warnings.push(message),
            }
        }
        directories.sort();
        files.sort_by(|left, right| left["path"].as_str().cmp(&right["path"].as_str()));
        Ok(json!({
            "root": project_dir, "directory": directory, "recursive": false, "complete": true,
            "generatedAt": unix_milliseconds(SystemTime::now()),
            "directories": directories.into_iter().map(|path| json!({"path": path})).collect::<Vec<_>>(),
            "files": files, "warnings": warnings.finish()
        }))
    }).await.map_err(|_| "目录读取线程异常".to_string())?
}

fn send_scan_batch(channel: &Channel<Value>, batch: &mut Vec<Value>, count: usize) -> Result<(), String> {
    if batch.is_empty() {
        return Ok(());
    }
    channel.send(json!({"type": "batch", "files": std::mem::take(batch), "completed": count}))
        .map_err(|_| "文件发现结果通道已关闭，扫描已停止".to_string())
}

fn discover_parquet(
    project_dir: &str,
    root: PathBuf,
    selected: PathBuf,
    directory: String,
    cancelled: &AtomicBool,
    channel: &Channel<Value>,
) -> Result<Value, String> {
    let mut pending = vec![selected];
    let mut warnings = BrowseWarnings::default();
    let mut batch = Vec::with_capacity(SCAN_BATCH_FILES);
    let mut batch_bytes = 128;
    let mut count = 0;
    let mut last_flush = Instant::now();
    while let Some(folder) = pending.pop() {
        if cancelled.load(Ordering::Relaxed) {
            break;
        }
        let entries = fs::symlink_metadata(&folder)
            .and_then(|metadata| {
                if !metadata.is_dir() || is_reparse(&metadata) {
                    return Err(std::io::Error::other("目录不再是普通目录"));
                }
                fs::read_dir(&folder)
            });
        let entries = match entries {
            Ok(entries) => entries,
            Err(_) => {
                warnings.push(format!("无法列出目录：{}", relative_path(&root, &folder)?));
                continue;
            }
        };
        for entry in entries {
            if cancelled.load(Ordering::Relaxed) {
                break;
            }
            if last_flush.elapsed() >= SCAN_BATCH_INTERVAL && !batch.is_empty() {
                send_scan_batch(channel, &mut batch, count)?;
                batch_bytes = 128;
                last_flush = Instant::now();
            }
            match entry.map_err(|_| "无法读取目录项".to_string()).and_then(|entry| browse_entry(&root, entry)) {
                Ok(Some(BrowseEntry::Directory(path, _))) => pending.push(path),
                Ok(Some(BrowseEntry::File(file))) => {
                    let bytes = serde_json::to_vec(&file).map_err(|_| "文件信息无法编码".to_string())?.len() + 1;
                    if !batch.is_empty() && batch_bytes + bytes > SCAN_BATCH_BYTES {
                        send_scan_batch(channel, &mut batch, count)?;
                        batch_bytes = 128;
                        last_flush = Instant::now();
                    }
                    if batch_bytes + bytes > SCAN_BATCH_BYTES {
                        warnings.push("文件路径过长，已跳过该文件".into());
                        continue;
                    }
                    batch_bytes += bytes;
                    batch.push(file);
                    count += 1;
                    if batch.len() >= SCAN_BATCH_FILES {
                        send_scan_batch(channel, &mut batch, count)?;
                        batch_bytes = 128;
                        last_flush = Instant::now();
                    }
                },
                Ok(None) => {},
                Err(message) => warnings.push(message),
            }
        }
    }
    send_scan_batch(channel, &mut batch, count)?;
    let summary = json!({
        "root": project_dir, "directory": directory,
        "generatedAt": unix_milliseconds(SystemTime::now()), "count": count,
        "warnings": warnings.finish(), "cancelled": cancelled.load(Ordering::Relaxed)
    });
    channel.send(json!({"type": "complete", "summary": summary.clone()}))
        .map_err(|_| "文件发现结果通道已关闭，扫描已停止".to_string())?;
    Ok(summary)
}

#[tauri::command(rename_all = "camelCase")]
async fn core_scan_parquet(
    app: tauri::AppHandle,
    project_dir: String,
    directory: String,
    on_batch: Channel<Value>,
) -> Result<Value, String> {
    if !Path::new(&project_dir).is_absolute() {
        return Err("请输入数据存储目录的绝对路径".into());
    }
    let cancelled = Arc::new(AtomicBool::new(false));
    {
        let state = app.state::<RuntimeState>();
        let mut active = state.parquet_scan.lock().map_err(|_| "无法更新文件发现状态".to_string())?;
        if let Some(previous) = active.as_ref() {
            previous.cancelled.store(true, Ordering::Relaxed);
        }
        *active = Some(ParquetScan { root: path_key(Path::new(&project_dir)), cancelled: cancelled.clone() });
    }
    tauri::async_runtime::spawn_blocking(move || {
        let result = (|| {
            let (root, selected, directory) = browse_directory(&project_dir, &directory)?;
            discover_parquet(&project_dir, root, selected, directory, &cancelled, &on_batch)
        })();
        let state = app.state::<RuntimeState>();
        let mut active = state.parquet_scan.lock().map_err(|_| "无法更新文件发现状态".to_string())?;
        if active.as_ref().is_some_and(|scan| Arc::ptr_eq(&scan.cancelled, &cancelled)) {
            *active = None;
        }
        result
    }).await.map_err(|_| "文件发现线程异常".to_string())?
}

#[tauri::command(rename_all = "camelCase")]
fn core_cancel_parquet_scan(app: tauri::AppHandle, project_dir: String) -> Result<(), String> {
    if !Path::new(&project_dir).is_absolute() {
        return Err("请输入数据存储目录的绝对路径".into());
    }
    let state = app.state::<RuntimeState>();
    let active = state.parquet_scan.lock().map_err(|_| "无法读取文件发现状态".to_string())?;
    if let Some(scan) = active.as_ref().filter(|scan| scan.root == path_key(Path::new(&project_dir))) {
        scan.cancelled.store(true, Ordering::Relaxed);
    }
    Ok(())
}

#[tauri::command(rename_all = "camelCase")]
async fn core_parquet_index_status(app: tauri::AppHandle, project_dir: String) -> Result<Value, String> {
    invoke_blocking(app, project_dir, "research-index-status", None, None).await
}

#[tauri::command(rename_all = "camelCase")]
async fn core_parquet_index_directory(
    app: tauri::AppHandle,
    project_dir: String,
    directory: String,
) -> Result<Value, String> {
    invoke_blocking(app, project_dir, "research-index-directory", Some(json!({"directory": directory})), None).await
}

#[tauri::command(rename_all = "camelCase")]
async fn core_build_parquet_index(app: tauri::AppHandle, project_dir: String) -> Result<Value, String> {
    invoke_blocking(app, project_dir, "research-index-build", None, None).await
}

#[tauri::command(rename_all = "camelCase")]
async fn core_parquet_metadata(
    app: tauri::AppHandle,
    project_dir: String,
    paths: Vec<String>,
    verify_frequency: Option<bool>,
) -> Result<Value, String> {
    if paths.is_empty() || paths.len() > 256 {
        return Err("每次只能读取 1 至 256 个 Parquet 文件的元数据".into());
    }
    invoke_blocking(app, project_dir, "research-file-metadata", Some(json!({
        "paths": paths, "verifyFrequency": verify_frequency.unwrap_or(false)
    })), None).await
}

#[tauri::command(rename_all = "camelCase")]
async fn core_preview_parquet(
    app: tauri::AppHandle,
    project_dir: String,
    path: String,
    columns: Option<Vec<String>>,
) -> Result<Value, String> {
    if columns.as_ref().is_some_and(|values| values.len() > 4) {
        return Err("每次最多预览 4 列".into());
    }
    let mut payload = json!({"path": path});
    if let Some(columns) = columns {
        payload["columns"] = json!(columns);
    }
    invoke_blocking(app, project_dir, "research-preview", Some(payload), None).await
}

#[tauri::command(rename_all = "camelCase")]
async fn core_environment(app: tauri::AppHandle, project_dir: String, refresh: Option<bool>) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        resolve_python(&app, &project_dir, refresh.unwrap_or(false)).map(|environment| environment.report)
    })
    .await
    .map_err(|_| "Python 环境检测线程异常".to_string())?
}

#[tauri::command(rename_all = "camelCase")]
async fn core_catalog(app: tauri::AppHandle, project_dir: String) -> Result<Value, String> {
    invoke_blocking(app, project_dir, "catalog", None, None).await
}

#[tauri::command(rename_all = "camelCase")]
async fn core_submit(app: tauri::AppHandle, project_dir: String, request: Value) -> Result<Value, String> {
    invoke_blocking(app, project_dir, "submit", Some(request), None).await
}

#[tauri::command(rename_all = "camelCase")]
async fn core_runs(app: tauri::AppHandle, project_dir: String) -> Result<Value, String> {
    invoke_blocking(app, project_dir, "list", None, None).await
}

#[tauri::command(rename_all = "camelCase")]
async fn core_run(app: tauri::AppHandle, project_dir: String, run_id: String) -> Result<Value, String> {
    invoke_blocking(app, project_dir, "get", None, Some(run_id)).await
}

#[tauri::command(rename_all = "camelCase")]
async fn core_logs(app: tauri::AppHandle, project_dir: String, run_id: String) -> Result<Value, String> {
    invoke_blocking(app, project_dir, "logs", None, Some(run_id)).await
}

#[tauri::command(rename_all = "camelCase")]
async fn core_research_snapshot(app: tauri::AppHandle, project_dir: String) -> Result<Value, String> {
    invoke_blocking(app, project_dir, "research-snapshot", None, None).await
}

#[tauri::command(rename_all = "camelCase")]
async fn core_by_request(app: tauri::AppHandle, project_dir: String, request_id: String) -> Result<Value, String> {
    invoke_blocking(app, project_dir, "by-request", None, Some(request_id)).await
}

fn main() {
    tauri::Builder::default()
        .manage(RuntimeState::default())
        .invoke_handler(tauri::generate_handler![
            core_progress,
            core_list_directory,
            core_scan_parquet,
            core_cancel_parquet_scan,
            core_parquet_index_status,
            core_parquet_index_directory,
            core_build_parquet_index,
            core_parquet_metadata,
            core_preview_parquet,
            core_environment,
            core_catalog,
            core_research_snapshot,
            core_by_request,
            core_submit,
            core_runs,
            core_run,
            core_logs
        ])
        .run(tauri::generate_context!())
        .expect("无法启动研究桌面窗口");
}

// AI_GENERATE_END ----------
