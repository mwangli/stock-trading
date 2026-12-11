// AI_GENERATE_START ---

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde_json::Value;
use std::io::Write;
use std::path::PathBuf;
use std::process::{Command, Stdio};

const MAX_REQUEST_BYTES: usize = 1024 * 1024;
const MAX_RESPONSE_BYTES: usize = 8 * 1024 * 1024;

fn invoke_core(
    python_executable: String,
    project_dir: String,
    verb: &'static str,
    request: Option<Value>,
    run_id: Option<String>,
) -> Result<Value, String> {
    let interpreter = PathBuf::from(&python_executable);
    if !interpreter.is_absolute() || !interpreter.is_file() {
        return Err("请选择已有 Python 解释器的绝对路径".into());
    }
    let home = PathBuf::from(&project_dir);
    if !home.is_absolute() || !home.is_dir() {
        return Err("请选择已有项目根目录的绝对路径".into());
    }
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

    let mut command = Command::new(interpreter);
    command
        .arg("-m")
        .arg("stock_trading.runtime.cli")
        .arg("--home")
        .arg(&home)
        .args(["--environment", "local", verb])
        .current_dir(&home)
        .env("PYTHONIOENCODING", "utf-8")
        .stdin(if payload.is_some() { Stdio::piped() } else { Stdio::null() })
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    if let Some(id) = run_id {
        command.args([if verb == "by-request" { "--request-id" } else { "--run-id" }, &id]);
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x0800_0000);
    }
    let mut child = command
        .spawn()
        .map_err(|_| "无法启动 Python，请检查解释器路径和核心模块安装".to_string())?;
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
    let output = child
        .wait_with_output()
        .map_err(|_| "无法读取 Python 执行结果，请查看本地任务日志".to_string())?;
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
        .map_err(|_| "Python 未返回单个 JSON 结果，请检查核心版本与本地日志".into())
}

async fn invoke_blocking(
    python_executable: String,
    project_dir: String,
    verb: &'static str,
    request: Option<Value>,
    run_id: Option<String>,
) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        invoke_core(python_executable, project_dir, verb, request, run_id)
    })
    .await
    .map_err(|_| "本地任务调用线程异常".to_string())?
}

#[tauri::command(rename_all = "camelCase")]
async fn core_catalog(python_executable: String, project_dir: String) -> Result<Value, String> {
    invoke_blocking(python_executable, project_dir, "catalog", None, None).await
}

#[tauri::command(rename_all = "camelCase")]
async fn core_submit(
    python_executable: String,
    project_dir: String,
    request: Value,
) -> Result<Value, String> {
    invoke_blocking(python_executable, project_dir, "submit", Some(request), None).await
}

#[tauri::command(rename_all = "camelCase")]
async fn core_runs(python_executable: String, project_dir: String) -> Result<Value, String> {
    invoke_blocking(python_executable, project_dir, "list", None, None).await
}

#[tauri::command(rename_all = "camelCase")]
async fn core_run(
    python_executable: String,
    project_dir: String,
    run_id: String,
) -> Result<Value, String> {
    invoke_blocking(python_executable, project_dir, "get", None, Some(run_id)).await
}

#[tauri::command(rename_all = "camelCase")]
async fn core_logs(
    python_executable: String,
    project_dir: String,
    run_id: String,
) -> Result<Value, String> {
    invoke_blocking(python_executable, project_dir, "logs", None, Some(run_id)).await
}

#[tauri::command(rename_all = "camelCase")]
async fn core_research_snapshot(python_executable: String, project_dir: String) -> Result<Value, String> {
    invoke_blocking(python_executable, project_dir, "research-snapshot", None, None).await
}

#[tauri::command(rename_all = "camelCase")]
async fn core_by_request(
    python_executable: String,
    project_dir: String,
    request_id: String,
) -> Result<Value, String> {
    invoke_blocking(python_executable, project_dir, "by-request", None, Some(request_id)).await
}

fn main() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![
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

// AI_GENERATE_END ---
