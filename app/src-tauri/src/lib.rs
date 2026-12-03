//! Оболочка: окно с веб-клиентом. Логика клиента — в Vue, «мозг» — в ядре.
//! На ПК оболочка добавляет то, чего веб-странице нельзя: значок в трее (окно закрывается в него и
//! остаётся наготове), один экземпляр, автозапуск, настройки подключения с этой машины и её службы.
// службы systemd разбираются только на Linux; на телефоне эта часть модуля не нужна
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
mod local;

use serde::Serialize;
use tauri::webview::{PermissionKind, PermissionResponse};
use tauri::Manager;

/// Что окну можно: микрофон — для кнопки 🎙, камера — для сканера QR на экране входа. Экран, геопозиция — нет.
/// На Linux без этого обработчика WebKitGTK молча отказывает, и страница видит «NotAllowedError».
fn permission(kind: PermissionKind) -> PermissionResponse {
    match kind {
        PermissionKind::Microphone | PermissionKind::Camera => PermissionResponse::Allow,
        _ => PermissionResponse::Deny,
    }
}

/// Адрес ядра и токен для клиента.
#[derive(Serialize)]
struct Conn {
    server: String,
    token: String,
}

#[derive(Serialize)]
struct Service {
    unit: String,
    title: String,
    note: String,
    optional: bool,
    active: bool,
    enabled: bool,
}

/// Есть ли значок в трее: без него окно нельзя прятать — его будет нечем вернуть.
#[cfg(desktop)]
struct HasTray(bool);

/// Настройки подключения из .env ядра на этой машине: `JARVIS_ENV_FILE` или `<config>/jarvis/env`
/// (установщик кладёт туда ссылку на .env). Нет файла или токена — клиент спросит их сам.
#[tauri::command]
fn local_conn(app: tauri::AppHandle) -> Option<Conn> {
    let path = std::env::var_os("JARVIS_ENV_FILE")
        .map(std::path::PathBuf::from)
        .or_else(|| app.path().config_dir().ok().map(|d| d.join("jarvis").join("env")))?;
    let text = std::fs::read_to_string(path).ok()?;
    Some(Conn { server: local::server(&text), token: local::env_value(&text, "JARVIS_API_TOKEN")? })
}

#[cfg(target_os = "linux")]
fn systemctl(args: &[String]) -> Result<String, String> {
    let out = std::process::Command::new("systemctl")
        .arg("--user")
        .args(args)
        .output()
        .map_err(|e| format!("systemctl не запустился: {e}"))?;
    if out.status.success() {
        Ok(String::from_utf8_lossy(&out.stdout).into_owned())
    } else {
        Err(String::from_utf8_lossy(&out.stderr).trim().to_string())
    }
}

/// Службы ассистента на этой машине; там, где systemd нет, список пуст.
#[tauri::command(async)]
fn services() -> Vec<Service> {
    #[cfg(target_os = "linux")]
    {
        let mut args = vec!["show".to_string(), "--property=Id,LoadState,ActiveState,UnitFileState".to_string()];
        args.extend(local::UNITS.iter().map(|u| format!("{}.service", u.0)));
        let states = local::parse_units(&systemctl(&args).unwrap_or_default());
        local::UNITS
            .iter()
            .filter_map(|(unit, title, note, optional)| {
                let state = states.iter().find(|s| s.unit == *unit)?;
                Some(Service {
                    unit: unit.to_string(),
                    title: title.to_string(),
                    note: note.to_string(),
                    optional: *optional,
                    active: state.active,
                    enabled: state.enabled,
                })
            })
            .collect()
    }
    #[cfg(not(target_os = "linux"))]
    Vec::new()
}

/// start, stop, restart, enable, disable для своей службы; возвращает новое состояние всех служб.
#[tauri::command(async)]
fn service_action(unit: String, action: String) -> Result<Vec<Service>, String> {
    let args = local::action_args(&unit, &action)?;
    #[cfg(target_os = "linux")]
    {
        systemctl(&args)?;
        Ok(services())
    }
    #[cfg(not(target_os = "linux"))]
    {
        let _ = args;
        Err("службами на этой системе приложение не управляет".to_string())
    }
}

/// Сохранить удалённый токен в системном хранилище ключей Linux (Secret Service / secret-tool).
/// Токен передаётся только через stdin, никогда в аргументах процесса.
#[tauri::command(async)]
fn keyring_save(token: String) -> bool {
    #[cfg(target_os = "linux")]
    {
        use std::io::Write;
        use std::process::{Command, Stdio};
        let Ok(mut child) = Command::new("secret-tool")
            .args(["store", "--label=Jarvis Core Token", "service", "jarvis-app", "account", "remote"])
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
        else {
            return false;
        };
        if let Some(mut stdin) = child.stdin.take() {
            let _ = stdin.write_all(token.as_bytes());
        }
        child.wait().is_ok_and(|s| s.success())
    }
    #[cfg(not(target_os = "linux"))]
    {
        let _ = token;
        false
    }
}

#[tauri::command(async)]
fn keyring_load() -> Option<String> {
    #[cfg(target_os = "linux")]
    {
        let out = std::process::Command::new("secret-tool")
            .args(["lookup", "service", "jarvis-app", "account", "remote"])
            .output()
            .ok()?;
        if !out.status.success() {
            return None;
        }
        let val = String::from_utf8_lossy(&out.stdout).trim().to_string();
        if val.is_empty() { None } else { Some(val) }
    }
    #[cfg(not(target_os = "linux"))]
    None
}

#[tauri::command(async)]
fn keyring_clear() -> bool {
    #[cfg(target_os = "linux")]
    {
        std::process::Command::new("secret-tool")
            .args(["clear", "service", "jarvis-app", "account", "remote"])
            .status()
            .is_ok_and(|s| s.success())
    }
    #[cfg(not(target_os = "linux"))]
    false
}

fn reveal(app: &tauri::AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        #[cfg(desktop)]
        let _ = window.unminimize();
        let _ = window.set_focus();
        let _ = window.eval("window.dispatchEvent(new CustomEvent('jarvis:tray-wake'))");
    }
}

#[cfg(desktop)]
fn trim_memory(app: &tauri::AppHandle) {
    for label in ["quick", "avatar"] {
        if let Some(w) = app.get_webview_window(label) {
            if !w.is_visible().unwrap_or(false) {
                let _ = w.destroy();
            }
        }
    }
    if let Some(main) = app.get_webview_window("main") {
        if !main.is_visible().unwrap_or(false) {
            let _ = main.eval("window.dispatchEvent(new CustomEvent('jarvis:tray-sleep'))");
        }
    }
}

/// Клиент зовёт, когда нужен владелец: звенит будильник или ждёт подтверждение. Спрятанное окно
/// показываем, видимое не трогаем — только просим внимания, чтобы не отбирать фокус у другой работы.
#[tauri::command]
fn show_window(app: tauri::AppHandle) {
    let Some(window) = app.get_webview_window("main") else { return };
    if window.is_visible().unwrap_or(false) {
        // на телефоне окно одно и всегда на виду, когда приложение открыто: просить внимания нечем
        #[cfg(desktop)]
        let _ = window.request_user_attention(Some(tauri::UserAttentionType::Informational));
    } else {
        reveal(&app);
    }
}

/// Быстрое окно: маленькое, поверх остальных; та же страница с меткой #quick. Повторный вызов прячет его.
#[cfg(desktop)]
fn toggle_quick(app: &tauri::AppHandle) {
    if let Some(window) = app.get_webview_window("quick") {
        if window.is_visible().unwrap_or(false) {
            let _ = window.hide();
        } else {
            let _ = window.show();
            let _ = window.set_focus();
        }
        return;
    }
    let built = tauri::WebviewWindowBuilder::new(app, "quick", tauri::WebviewUrl::App("index.html#quick".into()))
        .on_permission_request(|_, kind| permission(kind))
        .title("Jarvis — быстро")
        .inner_size(420.0, 620.0)
        .min_inner_size(340.0, 420.0)
        .always_on_top(true)
        .skip_taskbar(true)
        .center()
        .build();
    if let Err(e) = built {
        eprintln!("быстрое окно не открылось: {e}");
    }
}

/// Окно персонажа: ассистент с лицом, субтитры разговора и строка вопроса. Повторный вызов прячет его.
#[cfg(desktop)]
fn toggle_avatar(app: &tauri::AppHandle) {
    if let Some(window) = app.get_webview_window("avatar") {
        if window.is_visible().unwrap_or(false) {
            let _ = window.hide();
        } else {
            let _ = window.show();
            let _ = window.set_focus();
        }
        return;
    }
    let built = tauri::WebviewWindowBuilder::new(app, "avatar", tauri::WebviewUrl::App("index.html#avatar".into()))
        .on_permission_request(|_, kind| permission(kind))
        .title("Клод")
        .inner_size(380.0, 600.0)
        .min_inner_size(300.0, 440.0)
        .always_on_top(true)
        .build();
    if let Err(e) = built {
        eprintln!("окно персонажа не открылось: {e}");
    }
}

/// Из быстрого окна — в главное.
#[tauri::command]
fn open_main(app: tauri::AppHandle) {
    if let Some(quick) = app.get_webview_window("quick") {
        let _ = quick.hide();
    }
    reveal(&app);
}

/// Кнопка в шапке главного окна: показать или спрятать персонажа.
#[tauri::command]
fn open_avatar(app: tauri::AppHandle) {
    #[cfg(desktop)]
    toggle_avatar(&app);
    #[cfg(not(desktop))]
    let _ = app;
}

#[tauri::command]
fn hide_quick(app: tauri::AppHandle) {
    if let Some(quick) = app.get_webview_window("quick") {
        let _ = quick.hide();
    }
}

/// Открыть ссылку в браузере системы: в окне Tauri ссылки наружу не ведут. Только http и https.
#[tauri::command]
fn open_external(app: tauri::AppHandle, url: String) -> Result<(), String> {
    if !local::is_web_url(&url) {
        return Err("открываю только адреса http и https".to_string());
    }
    #[cfg(target_os = "linux")]
    let mut command = std::process::Command::new("xdg-open");
    #[cfg(target_os = "macos")]
    let mut command = std::process::Command::new("open");
    #[cfg(target_os = "windows")]
    let mut command = {
        let mut c = std::process::Command::new("rundll32");
        c.arg("url.dll,FileProtocolHandler");
        c
    };
    #[cfg(any(target_os = "linux", target_os = "macos", target_os = "windows"))]
    {
        let _ = app;
        command.arg(&url).spawn().map(|_| ()).map_err(|e| format!("браузер не открылся: {e}"))
    }
    #[cfg(mobile)]
    {
        use tauri_plugin_opener::OpenerExt;
        app.opener().open_url(url, None::<&str>).map_err(|e| format!("браузер не открылся: {e}"))
    }
    #[cfg(not(any(target_os = "linux", target_os = "macos", target_os = "windows", mobile)))]
    {
        let _ = (app, url);
        Err("на этой системе ссылки открывает сама страница".to_string())
    }
}

#[cfg(desktop)]
fn tray(app: &tauri::App) -> tauri::Result<()> {
    use tauri::menu::{Menu, MenuItem};
    use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};

    let open = MenuItem::with_id(app, "open", "Открыть Jarvis", true, None::<&str>)?;
    let quick = MenuItem::with_id(app, "quick", "Быстрое окно", true, None::<&str>)?;
    let avatar = MenuItem::with_id(app, "avatar", "Персонаж", true, None::<&str>)?;
    let trim = MenuItem::with_id(app, "trim", "Освободить память", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "Выйти", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&open, &quick, &avatar, &trim, &quit])?;
    let mut builder = TrayIconBuilder::with_id("main")
        .tooltip("Jarvis")
        .menu(&menu)
        .show_menu_on_left_click(false) // левый щелчок открывает окно (в Linux значок умеет только меню)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "open" => reveal(app),
            "quick" => toggle_quick(app),
            "avatar" => toggle_avatar(app),
            "trim" => trim_memory(app),
            "quit" => app.exit(0),
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. } = event {
                reveal(tray.app_handle());
            }
        });
    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }
    builder.build(app)?;
    Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let mut builder = tauri::Builder::default();
    #[cfg(mobile)]
    {
        builder = builder.plugin(tauri_plugin_opener::init());
    }
    #[cfg(desktop)]
    {
        builder = builder
            // второй запуск не открывает второе окно, а показывает первое — так работает и ярлык, и горячая клавиша;
            // `jarvis-app --quick` показывает или прячет быстрое окно
            .plugin(tauri_plugin_single_instance::init(|app, args, _cwd| {
                if args.iter().any(|a| a == "--quick") {
                    toggle_quick(app);
                } else if args.iter().any(|a| a == "--avatar") {
                    toggle_avatar(app);
                } else {
                    reveal(app);
                }
            }))
            .plugin(tauri_plugin_autostart::init(
                tauri_plugin_autostart::MacosLauncher::LaunchAgent,
                Some(vec!["--hidden"]),
            ))
            .on_window_event(|window, event| {
                if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                    // Вспомогательные окна (quick, avatar) закрываем по-настоящему, освобождая память WebKit;
                    // главное окно прячем в трей, если значок в трее есть.
                    if window.label() == "main" && window.app_handle().try_state::<HasTray>().is_some_and(|t| t.0) {
                        api.prevent_close();
                        let _ = window.hide();
                        if let Some(wv) = window.app_handle().get_webview_window("main") {
                            let _ = wv.eval("window.dispatchEvent(new CustomEvent('jarvis:tray-sleep'))");
                        }
                    }
                }
            });
    }
    builder
        .invoke_handler(tauri::generate_handler![
            local_conn, services, service_action, show_window, open_external, open_main, hide_quick, open_avatar,
            keyring_save, keyring_load, keyring_clear
        ])
        .setup(|app| {
            // главное окно создаётся здесь, а не в tauri.conf.json: только так ему можно дать микрофон
            let main = tauri::WebviewWindowBuilder::new(app, "main", tauri::WebviewUrl::App("index.html".into()))
                .on_permission_request(|_, kind| permission(kind));
            #[cfg(desktop)]
            let main = main.title("Jarvis").inner_size(460.0, 800.0).min_inner_size(360.0, 520.0).visible(false);
            main.build()?;
            #[cfg(desktop)]
            {
                let args: Vec<String> = std::env::args().collect();
                let has_tray = match tray(app) {
                    Ok(()) => true,
                    Err(e) => {
                        eprintln!("значок в трее не создан: {e}");
                        false
                    }
                };
                app.manage(HasTray(has_tray));
                if args.iter().any(|a| a == "--autostart") {
                    use tauri_plugin_autostart::ManagerExt;
                    if let Err(e) = app.autolaunch().enable() {
                        eprintln!("автозапуск не включён: {e}");
                    }
                }
                // окно создаётся скрытым: при входе в систему (--hidden) оно остаётся в трее
                let quick = args.iter().any(|a| a == "--quick");
                let avatar = args.iter().any(|a| a == "--avatar");
                if quick {
                    toggle_quick(app.handle());
                }
                if avatar {
                    toggle_avatar(app.handle());
                }
                if !(has_tray && (quick || avatar || args.iter().any(|a| a == "--hidden"))) {
                    reveal(app.handle());
                }
            }
            #[cfg(not(desktop))]
            let _ = app;
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("не удалось запустить приложение");
}
