# app.py
# Установка: pip install -r requirements.txt
# Запуск: streamlit run app.py
#
# Примечание:
# - Общие заявки и чаты синхронизируются через Supabase (при заданном Project URL).
# - Координаты пунктов назначения в Ростове-на-Дону заданы в DESTINATION_COORDS; часть точек ориентировочная.
# - Карта отображается через Leaflet в HTML-компоненте; отдельный пакет leafmap не нужен.
# - Чат и ввод сообщений реализованы средствами Streamlit.

import json
import html
from datetime import datetime, timedelta
import os
import sys
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Помогаем Python на Windows использовать UTF-8 для стандартного вывода/ошибок.
os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import streamlit as st
import streamlit.components.v1 as components

# Однострочный ввод госномера с фильтрацией каждого символа прямо в браузере.
_plate_component = components.declare_component(
    "russian_plate_input",
    path=str(Path(__file__).parent / "plate_input_component"),
)
_choice_component = components.declare_component(
    "native_choice_dropdown",
    path=str(Path(__file__).parent / "choice_dropdown_component"),
)
_gps_button_component = components.declare_component(
    "gps_enable_button",
    path=str(Path(__file__).parent / "gps_button_component"),
)


def native_select(label: str, options: List[str], value: str, key: str, label_func=None) -> str:
    """Мобильный нативный список без текстового поля и экранной клавиатуры."""
    safe_options = [{"value": str(item), "label": str(label_func(item) if label_func else item)} for item in options]
    selected = _choice_component(
        label=label,
        options=safe_options,
        value=str(value) if value is not None else "",
        key=key,
        default="",
    )
    return str(selected) if selected is not None else str(value or "")
try:
    from streamlit_cookies_controller import CookieController
except Exception:
    CookieController = None
# Используется только собственный GPS-компонент ниже.
# Старый streamlit-geolocation удалён: он создавал маленькую кнопку и пустое поле.
streamlit_geolocation = None

# OSRM запрашивает реальный маршрут по дорожной сети.
# requests обычно устанавливается вместе со Streamlit, но при необходимости:
# pip install requests
try:
    import requests
except Exception:
    requests = None


# ---------------------------------------------------------------------------
# 1. Константы приложения и демонстрационные координаты
# ---------------------------------------------------------------------------

# Пункты назначения в Ростове-на-Дону. Гагарина — главный корпус ДГТУ.
DESTINATIONS = [
    "Гагарина",
    "Проспект Мира",
    "Социалка",
    "Страна Советов",
    "Шаповалова",
]

DESTINATION_COORDS: Dict[str, Tuple[float, float]] = {
    "Гагарина": (47.2350, 39.7120),          # ДГТУ, площадь Гагарина
    "Проспект Мира": (47.2850, 39.7900),     # ориентировочная точка
    "Социалка": (47.223731, 39.732359),      # ул. Социалистическая, 162/32
    "Страна Советов": (47.2300, 39.7350),    # ориентировочная точка
    "Шаповалова": (47.2450, 39.7200),        # ориентировочная точка
}


# Водительская точка старта теперь берётся из GPS браузера, а не из списка районов.
ORIGINS = ["Моё текущее местоположение"]
LOCATIONS_COORDS: Dict[str, Tuple[float, float]] = {}



def destination_label(destination: str) -> str:
    """Короткая подпись пункта назначения."""
    labels = {
        "Гагарина": "Гагарина — ДГТУ",
        "Проспект Мира": "Проспект Мира",
        "Социалка": "Социалка",
        "Страна Советов": "Страна Советов",
        "Шаповалова": "Шаповалова",
    }
    return labels.get(destination, destination)


@st.cache_data(ttl=60 * 60 * 24 * 30, show_spinner=False)
def geocode_address(address: str) -> Optional[Tuple[float, float]]:
    """Находит координаты адреса через Nominatim и кэширует результат."""
    if requests is None:
        return None
    try:
        response = requests.get(
            "https://nominatim.openstreetmap.org/search",
            params={"format": "jsonv2", "limit": 1, "q": address, "countrycodes": "ru"},
            headers={"User-Agent": "RostovStudentRides/1.0 (route lookup)"},
            timeout=12,
        )
        response.raise_for_status()
        results = response.json()
        if not results:
            return None
        return float(results[0]["lat"]), float(results[0]["lon"])
    except Exception:
        return None


def get_road_route(start: Tuple[float, float], end: Tuple[float, float]) -> Tuple[List[List[float]], bool]:
    """Строит автомобильный маршрут OSRM от GPS водителя до выбранной точки."""
    fallback = [[float(start[0]), float(start[1])], [float(end[0]), float(end[1])]]
    if requests is None:
        return fallback, False
    url = (
        "https://router.project-osrm.org/route/v1/driving/"
        f"{start[1]},{start[0]};{end[1]},{end[0]}"
    )
    try:
        response = requests.get(
            url,
            params={"overview": "full", "geometries": "geojson", "steps": "false"},
            timeout=12,
        )
        response.raise_for_status()
        payload = response.json()
        routes = payload.get("routes", [])
        if payload.get("code") != "Ok" or not routes:
            return fallback, False
        coordinates = routes[0]["geometry"]["coordinates"]
        road_path = [[lat, lon] for lon, lat in coordinates]
        return (road_path, True) if len(road_path) >= 2 else (fallback, False)
    except Exception:
        return fallback, False


# ---------------------------------------------------------------------------
# Общее файловое хранилище для синхронизации разных браузерных сессий
# ---------------------------------------------------------------------------

DATA_FILE = Path(__file__).with_name("carpool_data.json")
APP_STATE_TABLE = "app_state"


# Publishable key предназначен для публичного клиента; права доступа ограничиваются RLS.
# Project URL проекта задан по предоставленной пользователем ссылке.
SUPABASE_PROJECT_URL = "https://rojvogowcrrrlrawkavm.supabase.co"
SUPABASE_PUBLISHABLE_KEY = "sb_publishable_Xm0mrIriiVRiO1strESy6Q_6HX4BGWa"


def _supabase_settings() -> Tuple[str, str]:
    """Получает Supabase Project URL и publishable/anon key из Secrets или окружения."""
    try:
        url = str(st.secrets.get("SUPABASE_URL", os.environ.get("SUPABASE_URL", SUPABASE_PROJECT_URL))).rstrip("/")
        # Принимаем и Project URL, и ссылку на REST endpoint (/rest/v1/).
        url = url.removesuffix("/rest/v1")
        key = str(st.secrets.get(
            "SUPABASE_PUBLISHABLE_KEY",
            st.secrets.get("SUPABASE_ANON_KEY", os.environ.get(
                "SUPABASE_PUBLISHABLE_KEY", os.environ.get("SUPABASE_ANON_KEY", SUPABASE_PUBLISHABLE_KEY)
            )),
        ))
        return url, key
    except Exception:
        return (
            str(os.environ.get("SUPABASE_URL", SUPABASE_PROJECT_URL)).rstrip("/").removesuffix("/rest/v1"),
            str(os.environ.get("SUPABASE_PUBLISHABLE_KEY", os.environ.get("SUPABASE_ANON_KEY", SUPABASE_PUBLISHABLE_KEY))),
        )


def _supabase_headers(url: str, key: str, prefer: str = "") -> Dict[str, str]:
    headers = {"apikey": key, "Content-Type": "application/json"}
    # Publishable keys (sb_publishable_...) are sent as apikey, not as a user JWT.
    if prefer:
        headers["Prefer"] = prefer
    return headers


def load_shared_data() -> Dict:
    """Читает единое состояние из Supabase; локальный JSON — запасной вариант."""
    defaults = {"active_requests": [], "next_request_id": 1, "chats": {}, "chat_participants": {}, "typing": {}, "user_profiles": {}}
    url, key = _supabase_settings()
    if url and key and requests is not None:
        try:
            response = requests.get(f"{url}/rest/v1/{APP_STATE_TABLE}?id=eq.1&select=data&limit=1", headers=_supabase_headers(url, key), timeout=10)
            response.raise_for_status()
            rows = response.json()
            if rows:
                data = rows[0].get("data", {})
                for name, value in defaults.items():
                    data.setdefault(name, value)
                return data
        except Exception as exc:
            st.warning(f"Не удалось загрузить данные из Supabase: {exc}")
    try:
        if DATA_FILE.exists():
            with DATA_FILE.open("r", encoding="utf-8") as file:
                data = json.load(file)
            for name, value in defaults.items():
                data.setdefault(name, value)
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return defaults


def save_shared_data() -> None:
    """Сохраняет заявки, чаты и статусы в Supabase, локально — при отсутствии подключения."""
    data = {"active_requests": st.session_state.active_requests, "next_request_id": st.session_state.next_request_id,
            "chats": st.session_state.chats, "chat_participants": st.session_state.chat_participants,
            "typing": st.session_state.get("typing", {}), "user_profiles": st.session_state.get("user_profiles", {})}
    url, key = _supabase_settings()
    if url and key and requests is not None:
        try:
            response = requests.post(f"{url}/rest/v1/{APP_STATE_TABLE}?on_conflict=id", headers=_supabase_headers(url, key, "resolution=merge-duplicates,return=minimal"),
                                    json={"id": 1, "data": data, "updated_at": datetime.now().isoformat()}, timeout=10)
            response.raise_for_status()
            return
        except Exception as exc:
            st.error(f"Supabase не сохранил данные: {exc}")
    try:
        temp = DATA_FILE.with_suffix(".tmp")
        with temp.open("w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
        temp.replace(DATA_FILE)
    except OSError as exc:
        st.error(f"Не удалось сохранить данные: {exc}")


def refresh_shared_data() -> None:
    data = load_shared_data()
    st.session_state.active_requests = data["active_requests"]
    st.session_state.next_request_id = data["next_request_id"]
    st.session_state.chats = data["chats"]
    st.session_state.chat_participants = data["chat_participants"]
    st.session_state.typing = data.get("typing", {})
    st.session_state.user_profiles = data.get("user_profiles", {})
    # Заявки в сервисе совместных поездок временные: убираем пустые и старые записи.
    cleaned = [r for r in st.session_state.active_requests if is_displayable_request(r) and not r.get("closed", False) and not is_request_expired(r)]
    if len(cleaned) != len(st.session_state.active_requests):
        removed_ids = {str(r.get("id")) for r in st.session_state.active_requests if r not in cleaned}
        st.session_state.active_requests = cleaned
        # Не оставляем чаты, связанные с удалёнными/просроченными заявками.
        for chat_key, meta in list(st.session_state.chat_participants.items()):
            if str(meta.get("request_id")) in removed_ids:
                st.session_state.chat_participants.pop(chat_key, None)
                st.session_state.chats.pop(chat_key, None)
        save_shared_data()


# ---------------------------------------------------------------------------
# Авторизация через Supabase Auth. Refresh-токен хранится в браузерной cookie.
# ---------------------------------------------------------------------------

AUTH_COOKIE_NAME = "ridesharing_refresh_token"


def supabase_auth_request(endpoint: str, payload: Dict) -> Dict:
    url, key = _supabase_settings()
    if not url or not key or requests is None:
        raise RuntimeError("Сервис авторизации недоступен. Проверьте подключение Supabase.")
    response = requests.post(
        f"{url}/auth/v1/{endpoint}",
        headers={"apikey": key, "Content-Type": "application/json"},
        json=payload,
        timeout=15,
    )
    try:
        body = response.json()
    except Exception:
        body = {}
    if not response.ok:
        message = body.get("msg") or body.get("message") or body.get("error_description") or body.get("error") or "Не удалось выполнить запрос."
        raise ValueError(str(message))
    return body


def apply_auth_session(auth_data: Dict, cookies) -> None:
    user = auth_data.get("user") or {}
    refresh_token = auth_data.get("refresh_token")
    if not user.get("id") or not refresh_token:
        raise ValueError("Supabase не вернул сессию. Возможно, требуется подтвердить email.")
    st.session_state.authenticated = True
    st.session_state.current_user_id = str(user["id"])
    st.session_state.auth_email = user.get("email", "")
    metadata = user.get("user_metadata") or {}
    metadata_name = str(metadata.get("display_name", "")).strip()[:40]
    profiles = st.session_state.get("user_profiles", {})
    if metadata_name and not str(profiles.get(str(user["id"]), "")).strip():
        profiles[str(user["id"])] = metadata_name
        st.session_state.user_profiles = profiles
        save_shared_data()
    cookies.set(AUTH_COOKIE_NAME, refresh_token, max_age=60 * 60 * 24 * 30, path="/", secure=True, same_site="Lax")


def restore_auth_session(cookies) -> None:
    if st.session_state.get("authenticated"):
        return
    token = cookies.get(AUTH_COOKIE_NAME)
    if not token:
        return
    try:
        data = supabase_auth_request("token?grant_type=refresh_token", {"refresh_token": token})
        apply_auth_session(data, cookies)
    except Exception:
        st.session_state.authenticated = False


def render_auth_gate(cookies) -> bool:
    """Вход и регистрация с обязательным подтверждением email одноразовым кодом."""
    if st.session_state.get("authenticated"):
        return True

    # Если регистрация уже начата, сначала показываем только экран подтверждения.
    pending = st.session_state.get("pending_email_verification")
    if pending:
        st.subheader("Подтверждение электронной почты")
        st.info(
            f"Мы отправили шестизначный код на **{pending['email']}**. "
            "Введите его ниже. Проверьте также папку «Спам»."
        )
        with st.form("email_otp_verify_form"):
            otp = st.text_input(
                "Шестизначный код",
                max_chars=6,
                placeholder="000000",
                help="Введите 6 цифр из письма.",
            )
            verify_submitted = st.form_submit_button(
                "Подтвердить почту",
                use_container_width=True,
            )

        if verify_submitted:
            code = str(otp).strip()
            if len(code) != 6 or not code.isdigit():
                st.error("Код должен состоять ровно из шести цифр.")
            else:
                try:
                    data = supabase_auth_request(
                        "verify",
                        {
                            "type": "signup",
                            "email": pending["email"],
                            "token": code,
                        },
                    )
                    apply_auth_session(data, cookies)
                    st.session_state.pending_email_verification = None
                    st.session_state.current_role = None
                    st.success("Электронная почта подтверждена. Добро пожаловать!")
                    st.rerun()
                except Exception:
                    st.error(
                        "Не удалось подтвердить код. Проверьте цифры и срок действия "
                        "письма или запросите новый код."
                    )

        col_resend, col_cancel = st.columns(2)
        with col_resend:
            if st.button("Отправить код повторно", use_container_width=True):
                try:
                    supabase_auth_request(
                        "resend",
                        {"type": "signup", "email": pending["email"]},
                    )
                    st.success("Новый код отправлен. Проверьте почту.")
                except Exception as exc:
                    st.error(f"Не удалось отправить код: {exc}")
        with col_cancel:
            if st.button("Назад", use_container_width=True):
                st.session_state.pending_email_verification = None
                st.rerun()
        return False

    st.subheader("Вход в Ride Sharing")
    st.caption("Войдите в аккаунт или зарегистрируйтесь. Для новой регистрации потребуется подтвердить почту.")
    mode = st.radio("Действие", ["Войти", "Регистрация"], horizontal=True, key="auth_mode")
    with st.form("account_auth_form"):
        registration_name = ""
        if mode == "Регистрация":
            registration_name = st.text_input("Ваше имя", placeholder="Например, Алексей", max_chars=40)
        email = st.text_input("Электронная почта", placeholder="name@example.com")
        password = st.text_input("Пароль", type="password", placeholder="Не менее 6 символов")
        submitted = st.form_submit_button(
            "Войти" if mode == "Войти" else "Создать аккаунт",
            use_container_width=True,
        )

    if submitted:
        normalized_email = email.strip().lower()
        if mode == "Регистрация" and not registration_name.strip():
            st.error("Введите имя — оно будет отображаться в чате.")
        elif not normalized_email or not password:
            st.error("Введите электронную почту и пароль.")
        elif len(password) < 6:
            st.error("Пароль должен содержать не менее 6 символов.")
        else:
            try:
                if mode == "Войти":
                    data = supabase_auth_request(
                        "token?grant_type=password",
                        {"email": normalized_email, "password": password},
                    )
                    apply_auth_session(data, cookies)
                    st.session_state.current_role = None
                    st.rerun()
                else:
                    data = supabase_auth_request(
                        "signup",
                        {
                            "email": normalized_email,
                            "password": password,
                            "data": {"display_name": registration_name.strip()[:40]},
                        },
                    )
                    user = data.get("user") or {}
                    identities = user.get("identities")
                    if identities == []:
                        st.error(
                            "На эту электронную почту уже зарегистрирован аккаунт. "
                            "Войдите в него или восстановите пароль."
                        )
                        return False

                    # Не авторизуем пользователя по ответу signup: доступ только
                    # после успешного /verify с одноразовым кодом.
                    if data.get("refresh_token"):
                        # Если подтверждение email отключено в Supabase, signup может
                        # сразу вернуть сессию. Не пропускаем это незаметно.
                        st.error(
                            "Supabase вернул сессию без подтверждения почты. "
                            "Включите Email confirmations в настройках Supabase Auth."
                        )
                        return False

                    st.session_state.pending_email_verification = {
                        "email": normalized_email,
                    }
                    st.rerun()
            except Exception as exc:
                message = str(exc)
                lowered = message.lower()
                if "already registered" in lowered or "already been registered" in lowered:
                    st.error(
                        "На эту электронную почту уже зарегистрирован аккаунт. "
                        "Войдите в него или восстановите пароль."
                    )
                else:
                    st.error(f"Не удалось выполнить операцию: {message}")
    return False


# ---------------------------------------------------------------------------
# 2. Начальная настройка состояния сессии
# ---------------------------------------------------------------------------

def initialize_state() -> None:
    """Создаёт состояние; ID и выбранная роль сохраняются в URL между перезагрузками."""
    # Streamlit может создать новую серверную сессию после обновления страницы.
    # Стабильный ID в query-параметре позволяет узнать того же пользователя снова.
    try:
        params = st.query_params
        persistent_id = str(params.get("uid", "")).strip()
        if not persistent_id or len(persistent_id) > 80:
            persistent_id = f"user-{uuid.uuid4().hex}"
            params["uid"] = persistent_id
        role_param = str(params.get("role", "")).strip().lower()
        persistent_role = {"driver": "Водитель", "passenger": "Пассажир"}.get(role_param)
    except Exception:
        persistent_id = f"user-{uuid.uuid4().hex[:8]}"
        persistent_role = None

    defaults = {
        "active_requests": [],
        "next_request_id": 1,
        "current_user_id": persistent_id,
        "authenticated": False,
        "auth_email": "",
        "current_role": persistent_role,
        "target_university": DESTINATIONS[0],
        "chats": {},
        "chat_participants": {},
        "typing": {},
        "user_profiles": {},
        "driver_request_ids": [],
        "selected_chat_key": None,
        "last_response": None,
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


def get_user_display_name(user_id: str) -> str:
    profiles = st.session_state.get("user_profiles", {})
    name = str(profiles.get(str(user_id), "")).strip()
    return name or f"Пользователь {str(user_id)[-5:]}"


def save_current_user_profile(user_id: str, widget_key: str) -> None:
    name = str(st.session_state.get(widget_key, "")).strip()[:40]
    if name:
        st.session_state.user_profiles[str(user_id)] = name
        save_shared_data()


def is_request_expired(request: Dict) -> bool:
    """Скрывает заявки старше 24 часов, чтобы объявления не висели бесконечно."""
    created = request.get("created_at")
    if not created:
        return True
    try:
        created_at = datetime.fromisoformat(str(created).replace("Z", "+00:00"))
        now = datetime.now(created_at.tzinfo) if created_at.tzinfo else datetime.now()
        return now - created_at > timedelta(hours=24)
    except (TypeError, ValueError):
        return True


def create_user_id() -> str:
    """Возвращает короткий уникальный ID для пользователя."""
    return f"user-{uuid.uuid4().hex[:8]}"


def get_chat_key(request_id: int, passenger_id: str) -> str:
    """Создаёт уникальный ключ чата для конкретной заявки и пассажира."""
    return f"{request_id}:{passenger_id}"


# ---------------------------------------------------------------------------
# 3. Работа с заявками и чатами
# ---------------------------------------------------------------------------

def create_request(
    driver_id: str,
    origin_coords: Tuple[float, float],
    destination: str,
    free_seats: int,
    vehicle_make: str,
    vehicle_color: str,
    vehicle_plate: str,
) -> Dict:
    """Создаёт заявку водителя, сохраняет её в session_state и возвращает."""
    existing_active = [
        item for item in st.session_state.active_requests
        if str(item.get("driver_id")) == str(driver_id)
        and not item.get("closed", False)
        and not is_request_expired(item)
    ]
    if existing_active:
        raise ValueError("У вас уже есть активная заявка. Сначала закройте её, затем сможете создать новую.")
    if not valid_russian_plate(vehicle_plate):
        raise ValueError("Госномер не соответствует формату РФ: А123ВС161.")
    request_id = st.session_state.next_request_id
    st.session_state.next_request_id += 1

    destination_coords = DESTINATION_COORDS.get(destination)
    if not destination_coords:
        raise ValueError(f"Неизвестный пункт назначения: {destination_label(destination)}")
    path, road_route_found = get_road_route(origin_coords, destination_coords)

    request = {
        "id": request_id,
        "driver_id": driver_id,
        "driver_name": get_user_display_name(driver_id),
        "created_at": datetime.now().isoformat(),
        "origin": "Текущее местоположение водителя",
        "origin_coords": [float(origin_coords[0]), float(origin_coords[1])],
        "destination": destination,
        "destination_coords": [float(destination_coords[0]), float(destination_coords[1])],
        "free_seats": int(free_seats),
        "vehicle_make": vehicle_make.strip(),
        "vehicle_color": vehicle_color.strip(),
        "vehicle_plate": vehicle_plate.strip().upper(),
        "closed": False,
        "path": path,
        "road_route_found": road_route_found,
        "passengers": [],
    }
    st.session_state.active_requests.append(request)
    st.session_state.driver_request_ids.append(request_id)
    save_shared_data()
    return request


def find_request(request_id: int) -> Optional[Dict]:
    """Находит заявку по ID; возвращает None, если она не найдена."""
    for request in st.session_state.active_requests:
        if request["id"] == request_id:
            return request
    return None


def respond_to_request(request: Dict, passenger_id: str, target: str) -> Optional[str]:
    """
    Проверяет совпадение университета и наличие мест.
    При успешном отклике уменьшает количество мест и создаёт отдельный чат.
    """
    if request["destination"] != target:
        return None
    if request["free_seats"] <= 0:
        return None

    chat_key = get_chat_key(request["id"], passenger_id)
    if passenger_id in request.get("passengers", []):
        return chat_key
    # Если пассажир ранее отказался, но решил вернуться, используем прежний чат
    # и снова резервируем место, не создавая дубликат диалога.
    if chat_key in st.session_state.chats:
        request["free_seats"] -= 1
        request.setdefault("passengers", []).append(passenger_id)
        participants = st.session_state.chat_participants.setdefault(chat_key, {
            "request_id": request["id"],
            "driver_id": request["driver_id"],
            "passenger_id": passenger_id,
            "driver_name": get_user_display_name(request["driver_id"]),
            "passenger_name": get_user_display_name(passenger_id),
        })
        participants["cancelled"] = False
        participants.pop("cancelled_at", None)
        save_shared_data()
        return chat_key

    request["free_seats"] -= 1
    request.setdefault("passengers", []).append(passenger_id)
    st.session_state.chats[chat_key] = [
        {
            "sender": "Система",
            "sender_id": "system",
            "text": (
                f"Чат создан. Маршрут: {request['origin']} → "
                f"{request['destination']}. Водитель: {get_user_display_name(request['driver_id'])}."
            ),
        }
    ]
    st.session_state.chat_participants[chat_key] = {
        "request_id": request["id"],
        "driver_id": request["driver_id"],
        "passenger_id": passenger_id,
        "driver_name": get_user_display_name(request["driver_id"]),
        "passenger_name": get_user_display_name(passenger_id),
    }
    st.session_state.selected_chat_key = chat_key
    save_shared_data()
    return chat_key


def cancel_passenger_response(request: Dict, passenger_id: str) -> bool:
    """Отменяет место пассажира, возвращает его в свободные и сохраняет поездку."""
    passengers = request.setdefault("passengers", [])
    if passenger_id not in passengers:
        return False
    passengers.remove(passenger_id)
    if not request.get("closed", False):
        request["free_seats"] = int(request.get("free_seats", 0)) + 1
    request.setdefault("cancelled_passengers", []).append(passenger_id)
    chat_key = get_chat_key(request["id"], passenger_id)
    participants = st.session_state.chat_participants.get(chat_key)
    if participants:
        participants["cancelled"] = True
        participants["cancelled_at"] = datetime.now().isoformat()
    save_shared_data()
    return True


def send_chat_message(chat_key: str, sender: str, sender_id: str, text: str) -> None:
    """Добавляет непустое сообщение в выбранный чат."""
    clean_text = text.strip()
    if not clean_text:
        return
    if chat_key not in st.session_state.chats:
        st.session_state.chats[chat_key] = []
    st.session_state.chats[chat_key].append(
        {"sender": sender, "sender_id": sender_id, "text": clean_text, "time": datetime.now().strftime("%H:%M")}
    )
    save_shared_data()


# ---------------------------------------------------------------------------
# 4. Отображение карты и маршрута
# ---------------------------------------------------------------------------

def render_route_map(request: Dict, map_key: str, passenger_view: bool = False, live_tracking: bool = False) -> None:
    # Двусторонний обмен GPS между водителем и пассажирами.
    path = request.get("path") or []
    if not path:
        st.info("Маршрут пока не построен.")
        return
    supabase_url, supabase_key = _supabase_settings()
    driver_mode = not passenger_view
    current_user_id = str(st.session_state.get("current_user_id", ""))
    participant_id = str(request.get("driver_id", "")) if driver_mode else current_user_id
    participant_role = "driver" if driver_mode else "passenger"
    counterpart_ids = list(request.get("passengers", [])) if driver_mode else [str(request.get("driver_id", ""))]
    can_track = driver_mode or bool(live_tracking)
    if not can_track:
        st.caption("Предварительный просмотр маршрута. Чтобы видеть друг друга, сначала откликнитесь на заявку.")
    elif driver_mode:
        st.caption("Включите геолокацию, чтобы пассажиры видели ваше движение. Вы увидите пассажиров, которые тоже включили геолокацию.")
    else:
        st.caption("Включите геолокацию, чтобы водитель видел ваше положение. На карте также отображается водитель.")
    if can_track and (not supabase_url or not supabase_key):
        st.warning("Для обмена геопозицией требуется подключение Supabase.")
    destination_coords = request.get("destination_coords") or path[-1]
    config = {"url": supabase_url, "key": supabase_key, "request_id": str(request.get("id", "")),
              "participant_id": participant_id, "participant_role": participant_role,
              "counterpart_ids": counterpart_ids, "can_track": can_track,
              "driver_mode": driver_mode}
    map_html = r'''<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"><script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<link rel="stylesheet" href="https://unpkg.com/@tomickigrzegorz/leaflet-rotate@0.3.0/dist/leaflet-rotate.css"><script src="https://unpkg.com/@tomickigrzegorz/leaflet-rotate@0.3.0/dist/leaflet-rotate.umd.min.js"></script>
<style>
*{box-sizing:border-box}html,body{margin:0;padding:0;background:transparent;color:#17243a;font-family:system-ui,-apple-system,Segoe UI,sans-serif}.map-shell{width:100%;border:1px solid #dce5f1;border-radius:16px;background:#fff;overflow:hidden;box-shadow:0 2px 10px rgba(20,50,90,.07)}.map-top{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:10px 12px;background:#f7faff;border-bottom:1px solid #e5edf7}.map-title{font-size:14px;font-weight:700}.live-pill{font-size:11px;color:#176b45;background:#e8f7ef;border-radius:20px;padding:5px 9px;white-space:nowrap}.toolbar{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;padding:9px 10px 10px}.toolbar button{min-width:0;width:100%;min-height:42px;border:0;border-radius:11px;padding:9px 10px;background:#1769e0;color:white;font-size:14px;font-weight:650;cursor:pointer}.toolbar button.secondary{background:#edf4ff;color:#174ea6}.map-area{position:relative;width:100%}#map{height:clamp(340px,44vh,470px);width:100%;background:#e8eef5;touch-action:none}.rotate-dial{position:absolute;right:12px;top:12px;z-index:1001;width:48px;height:48px;border-radius:50%;background:#fff;box-shadow:0 2px 10px #0003;display:flex;align-items:center;justify-content:center;touch-action:none;user-select:none;cursor:grab;border:1px solid #d8e2ee}.rotate-dial:active{cursor:grabbing}.rotate-dial span{font-size:28px;line-height:1;color:#1769e0;display:block;transform-origin:50% 50%}.map-zoom{position:absolute;right:12px;bottom:12px;z-index:1000;display:flex;flex-direction:column;gap:8px}.map-zoom button{width:44px;height:44px;border:0;border-radius:13px;background:#fff;color:#173b61;font-size:30px;font-weight:600;line-height:1;box-shadow:0 2px 10px #0003;cursor:pointer;touch-action:manipulation}.map-zoom button:active{background:#eaf2ff}.status{display:flex;align-items:center;gap:8px;min-height:38px;padding:8px 12px;color:#526174;font-size:12px;line-height:1.35;background:#fff;border-top:1px solid #edf1f6}.status-dot{width:8px;height:8px;flex:0 0 8px;border-radius:50%;background:#9aa8b8}.status-dot.on{background:#16a36a}.leaflet-control-attribution{font-size:10px!important}.leaflet-control-container{pointer-events:none}.leaflet-control{pointer-events:auto}.leaflet-top,.leaflet-bottom{z-index:800}.leaflet-top.leaflet-right{right:8px;top:8px}.leaflet-bottom.leaflet-right{right:8px;bottom:8px}.leaflet-control-attribution .leaflet-attribution-flag{display:none!important}.person-marker{width:34px;height:34px;border:3px solid white;border-radius:50% 50% 50% 0;transform:rotate(-45deg);box-shadow:0 2px 7px #0004;display:flex;align-items:center;justify-content:center;color:white;font-size:15px}.person-marker span{transform:rotate(45deg)}@media(max-width:520px){.toolbar{display:grid;grid-template-columns:1fr 1fr}.toolbar button{width:100%;min-height:44px}#map{height:42vh;min-height:330px;max-height:430px}.map-zoom{right:10px;bottom:10px}.rotate-dial{right:10px;top:10px;width:44px;height:44px}.map-zoom button{width:42px;height:42px}.map-top{padding:9px 10px}}
</style></head><body><div class="map-shell"><div class="map-top"><div class="map-title">Карта поездки</div><div class="live-pill" id="live-pill">Ожидание участников</div></div>
<div class="toolbar"><button id="locate" type="button">◎ Моё местоположение</button><button id="follow" type="button" class="secondary">Следить за мной: выкл.</button><button id="track" type="button" class="secondary" style="display:none">Включить геолокацию</button><button id="navigate-via-passenger" type="button" class="secondary" style="display:none">Построить навигацию через пассажира</button></div>
<div class="map-area"><div id="map" role="application" aria-label="Карта поездки"></div><div class="rotate-dial" id="rotate-dial" role="slider" aria-label="Повернуть карту" title="Перетащите компас, чтобы повернуть карту"><span id="rotate-arrow">↑</span></div><div class="map-zoom" aria-label="Масштаб карты"><button id="zoom-in" type="button" aria-label="Приблизить карту">+</button><button id="zoom-out" type="button" aria-label="Отдалить карту">−</button></div></div><div class="status"><span class="status-dot" id="status-dot"></span><span id="status" aria-live="polite">Карта загружена</span></div></div>
<script>(()=>{
const route=__PATH__,dest=__DEST__,cfg=__CFG__;
const map=L.map('map',{zoomControl:false,zoom:true,touchZoom:true,rotate:true,bearing:0,touchRotate:true,dragRotate:true,shiftKeyRotate:true,rotateClockwise:true,rotateControl:false,preventPageGestures:true}).setView(route[0],12);
L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',{maxZoom:19,attribution:'© OpenStreetMap'}).addTo(map);
document.getElementById('zoom-in').addEventListener('click',()=>map.zoomIn());
document.getElementById('zoom-out').addEventListener('click',()=>map.zoomOut());
// Touch gestures are handled by leaflet-rotate itself: pinch zoom and
// two-finger rotation work together. Do not intercept map pointer events here,
// otherwise Leaflet's native touchZoom handler gets disabled.
const mapEl=document.getElementById('map'),dial=document.getElementById('rotate-dial'),arrow=document.getElementById('rotate-arrow');
const normBearing=v=>((v%360)+360)%360;
function applyBearing(v){if(typeof map.setBearing==='function'){map.setBearing(normBearing(v));}}
function syncBearing(){const b=typeof map.getBearing==='function'?normBearing(map.getBearing()):0;arrow.style.transform='rotate('+b+'deg)';dial.setAttribute('aria-valuenow',String(Math.round(b)));mapEl.setAttribute('aria-label','Карта поездки, поворот '+Math.round(b)+' градусов');}
map.on('rotate',syncBearing);syncBearing();
mapEl.addEventListener('contextmenu',e=>e.preventDefault());
let dialPointer=null;
function dialBearing(e){const r=dial.getBoundingClientRect(),a=Math.atan2(e.clientY-(r.top+r.height/2),e.clientX-(r.left+r.width/2))*180/Math.PI;applyBearing(a+90);}
dial.addEventListener('pointerdown',e=>{e.preventDefault();dialPointer=e.pointerId;dial.setPointerCapture(e.pointerId);map.dragging.disable();dialBearing(e)});
dial.addEventListener('pointermove',e=>{if(dialPointer===e.pointerId){e.preventDefault();dialBearing(e)}});
function endDial(e){if(dialPointer===e.pointerId){dialPointer=null;map.dragging.enable()}}
dial.addEventListener('pointerup',endDial);dial.addEventListener('pointercancel',endDial);
const status=document.getElementById('status'),dot=document.getElementById('status-dot'),btn=document.getElementById('track'),pill=document.getElementById('live-pill'),navBtn=document.getElementById('navigate-via-passenger');let line=L.polyline(route,{color:'#1769e0',weight:5,opacity:.88}).addTo(map);L.marker(dest).addTo(map).bindPopup('Пункт назначения');L.circleMarker(route[0],{radius:6,color:'#fff',weight:2,fillColor:'#1769e0',fillOpacity:1}).addTo(map).bindPopup('Точка отправления');map.fitBounds(line.getBounds().pad(.14));
let watchId=null,lastSent=0,ownPosition=null,pickupPosition=null,lastRoutedAt=0,routeBusy=false,autoFollow=false;const followBtn=document.getElementById('follow');followBtn.addEventListener('click',()=>{autoFollow=!autoFollow;followBtn.textContent=autoFollow?'Следить за мной: вкл.':'Следить за мной: выкл.';followBtn.classList.toggle('secondary',!autoFollow);if(autoFollow&&ownPosition)map.setView(ownPosition,Math.max(map.getZoom(),16),{animate:true});say(autoFollow?'Карта будет следовать за вашим местоположением':'Автоследование выключено',autoFollow)});const markers={};function say(t,on=false){status.textContent=t;dot.classList.toggle('on',on)}function icon(role){const c=role==='driver'?'#1769e0':'#16a36a',v=role==='driver'?'В':'П';return L.divIcon({className:'',html:`<div class="person-marker" style="background:${c}"><span>${v}</span></div>`,iconSize:[34,34],iconAnchor:[17,32]})}
function showPerson(row){const role=row.role==='driver'?'driver':'passenger',id=String(row.participant_id),key=role+':'+id,ll=[Number(row.lat),Number(row.lon)];if(!Number.isFinite(ll[0])||!Number.isFinite(ll[1]))return;if(!markers[key])markers[key]=L.marker(ll,{icon:icon(role)}).addTo(map).bindPopup(role==='driver'?'Водитель':'Пассажир');else markers[key].setLatLng(ll)}
function distanceMeters(a,b){if(!a||!b)return Infinity;const R=6371000,rad=x=>x*Math.PI/180,d1=(b[0]-a[0])*Math.PI/180,d2=(b[1]-a[1])*Math.PI/180;const h=Math.sin(d1/2)**2+Math.cos(rad(a[0]))*Math.cos(rad(b[0]))*Math.sin(d2/2)**2;return 2*R*Math.asin(Math.sqrt(h))}
let lastRoutedPickup=null,lastRoutedOrigin=null;
async function updateViaPassengerRoute(force=false){if(!cfg.driver_mode||!ownPosition||!pickupPosition)return;navBtn.style.display='block';const pickupMoved=distanceMeters(lastRoutedPickup,pickupPosition)>20,driverMoved=distanceMeters(lastRoutedOrigin,ownPosition)>35;if(!force&&lastRoutedPickup&&!pickupMoved&&!driverMoved)return;if(routeBusy||(!force&&Date.now()-lastRoutedAt<7000))return;routeBusy=true;lastRoutedAt=Date.now();const requestedPickup=pickupPosition.slice(),requestedOrigin=ownPosition.slice();try{const coords=[requestedOrigin,requestedPickup,dest].map(p=>p[1]+','+p[0]).join(';');const url='https://router.project-osrm.org/route/v1/driving/'+coords+'?overview=full&geometries=geojson&steps=true';const r=await fetch(url);if(!r.ok)throw Error('Маршрутизатор временно недоступен');const data=await r.json();if(data.code!=='Ok'||!data.routes?.length)throw Error('Не удалось построить маршрут через пассажира');const pts=data.routes[0].geometry.coordinates.map(c=>[c[1],c[0]]);line.setLatLngs(pts);lastRoutedPickup=requestedPickup;lastRoutedOrigin=requestedOrigin;map.fitBounds(line.getBounds().pad(.12));say('Маршрут обновлён через актуальное место пассажира',true);navBtn.dataset.ready='1'}catch(e){say('Не удалось перестроить маршрут через пассажира: '+e.message)}finally{routeBusy=false}}
navBtn.addEventListener('click',()=>{if(!ownPosition||!pickupPosition){say('Нужны GPS-координаты водителя и пассажира');return}const origin=ownPosition.join(','),waypoint=pickupPosition.join(','),destination=dest.join(',');const url='https://www.google.com/maps/dir/?api=1&origin='+encodeURIComponent(origin)+'&destination='+encodeURIComponent(destination)+'&waypoints='+encodeURIComponent(waypoint)+'&travelmode=driving';window.open(url,'_blank','noopener')});
async function savePosition(lat,lon){const u=cfg.url+'/rest/v1/trip_locations?on_conflict=request_id,participant_id';const r=await fetch(u,{method:'POST',headers:{'apikey':cfg.key,'Authorization':'Bearer '+cfg.key,'Content-Type':'application/json','Prefer':'resolution=merge-duplicates,return=minimal'},body:JSON.stringify({request_id:cfg.request_id,participant_id:cfg.participant_id,role:cfg.participant_role,lat,lon,updated_at:new Date().toISOString()})});if(!r.ok){const detail=(await r.text()).slice(0,240);if(r.status===404)throw Error('HTTP 404: таблица trip_locations не найдена. Выполните SQL-файл supabase_trip_locations_fix.sql в Supabase → SQL Editor. '+detail);throw Error('HTTP '+r.status+' '+detail)}}
async function poll(){if(!cfg.url||!cfg.key||!cfg.request_id)return;try{const u=cfg.url+'/rest/v1/trip_locations?request_id=eq.'+encodeURIComponent(cfg.request_id)+'&select=participant_id,role,lat,lon,updated_at';const r=await fetch(u,{headers:{'apikey':cfg.key,'Authorization':'Bearer '+cfg.key}});if(!r.ok){const detail=(await r.text()).slice(0,240);if(r.status===404)throw Error('HTTP 404: таблица trip_locations не найдена. Выполните SQL-файл supabase_trip_locations_fix.sql в Supabase → SQL Editor. '+detail);throw Error('HTTP '+r.status+' '+detail)}const rows=await r.json();let n=0,freshPassengers=[];for(const row of rows){const id=String(row.participant_id);if(id===String(cfg.participant_id))continue;
 // Для водителя доверяем составу участников, записанному в строке поездки,
 // request_id уже ограничивает выборку конкретной поездкой, поэтому не фильтруем
 // по counterpart_ids: этот список мог устареть после отклика пассажира.
 if(cfg.driver_mode){if(row.role!=='passenger')continue}
 else if(row.role!=='driver')continue;
 const age=(Date.now()-new Date(row.updated_at).getTime())/1000;if(Number.isFinite(age)&&age<=90){showPerson(row);n++;if(cfg.driver_mode&&row.role==='passenger')freshPassengers.push(row)}}if(cfg.driver_mode&&freshPassengers.length){freshPassengers.sort((a,b)=>distanceMeters(ownPosition,[Number(a.lat),Number(a.lon)])-distanceMeters(ownPosition,[Number(b.lat),Number(b.lon)]));const chosen=freshPassengers[0];pickupPosition=[Number(chosen.lat),Number(chosen.lon)];await updateViaPassengerRoute()}if(n){pill.textContent='Участник на карте';if(!cfg.driver_mode)say('Положение водителя обновляется автоматически · каждые 3 секунды',true)}else{if(cfg.driver_mode)pickupPosition=null;pill.textContent='Ожидание участников';say('Нет свежих координат пассажира этой поездки. Попросите пассажира открыть эту поездку и включить GPS.')}}catch(e){say('Не удалось обновить геопозицию: '+e.message)}}
if(cfg.can_track){btn.style.display='block';btn.addEventListener('click',()=>{if(watchId!==null){navigator.geolocation.clearWatch(watchId);watchId=null;btn.textContent='Включить геолокацию';say('Передача геопозиции остановлена');return}if(!navigator.geolocation){say('Браузер не поддерживает геолокацию');return}btn.textContent='Остановить геолокацию';say('Ожидаем разрешение браузера на геолокацию…');watchId=navigator.geolocation.watchPosition(async p=>{const lat=p.coords.latitude,lon=p.coords.longitude;ownPosition=[lat,lon];if(autoFollow)map.setView(ownPosition,Math.max(map.getZoom(),16),{animate:true});showPerson({participant_id:cfg.participant_id,role:cfg.participant_role,lat,lon});if(Date.now()-lastSent>3000){lastSent=Date.now();try{await savePosition(lat,lon);say('Ваша геопозиция передаётся участнику поездки',true);pill.textContent='Вы на карте'}catch(e){say('Не удалось отправить координаты: '+e.message)}}},e=>say(({1:'Разрешите доступ к геолокации в браузере',2:'Не удалось определить местоположение',3:'Истекло время ожидания GPS'})[e.code]||'Ошибка геолокации'),{enableHighAccuracy:true,maximumAge:2000,timeout:15000})})}
if(cfg.url&&cfg.key){poll();setInterval(poll,3000)}document.getElementById('locate').addEventListener('click',()=>{if(!navigator.geolocation){say('Геолокация не поддерживается');return}navigator.geolocation.getCurrentPosition(p=>{const a=[p.coords.latitude,p.coords.longitude];ownPosition=a;map.setView(a,16);showPerson({participant_id:cfg.participant_id,role:cfg.participant_role,lat:a[0],lon:a[1]});if(cfg.driver_mode)updateViaPassengerRoute(true);say('Показано ваше текущее местоположение')},()=>say('Разрешите доступ к местоположению'),{enableHighAccuracy:true,timeout:12000})});setTimeout(()=>map.invalidateSize(),250);
})();</script></body></html>'''
    map_html = (map_html.replace('__PATH__', json.dumps(path, ensure_ascii=False))
                .replace('__DEST__', json.dumps([float(destination_coords[0]), float(destination_coords[1])]))
                .replace('__CFG__', json.dumps(config, ensure_ascii=False)))
    st.components.v1.html(map_html, height=500, scrolling=False)


# ---------------------------------------------------------------------------
# 5. Компоненты интерфейса: заявки
# ---------------------------------------------------------------------------

def render_request_card(request: Dict, passenger_view: bool = False) -> None:
    """Показывает заявку и сначала предлагает изучить маршрут, затем откликнуться."""
    with st.container(border=True):
        st.markdown(f"**Заявка #{request['id']}**")
        st.write(f"**Маршрут:** {request['origin']} → {destination_label(request['destination'])}")
        if request.get("closed", False):
            st.caption("Заявка закрыта водителем")
            return
        st.write(f"**Свободных мест:** {request['free_seats']}")
        car = " · ".join(part for part in [request.get("vehicle_color", ""), request.get("vehicle_make", ""), request.get("vehicle_plate", "")] if part)
        if car:
            st.write(f"**Автомобиль:** {car}")

        has_joined = st.session_state.current_user_id in request.get("passengers", [])
        if passenger_view:
            st.caption("Сначала посмотрите маршрут, затем решите, подходит ли вам поездка.")

        # Предварительный просмотр маршрута доступен до отклика.
        if st.button(
            "Открыть маршрут на карте" if passenger_view else "Показать маршрут на карте",
            key=f"map_{request['id']}_{'p' if passenger_view else 'd'}",
            use_container_width=True,
        ):
            st.session_state[f"show_map_{request['id']}"] = not st.session_state.get(
                f"show_map_{request['id']}", False
            )

        if st.session_state.get(f"show_map_{request['id']}", False):
            render_route_map(
                request,
                map_key=f"route_map_{request['id']}",
                passenger_view=passenger_view,
                live_tracking=bool(passenger_view and has_joined),
            )

        if passenger_view:
            current_user_id = st.session_state.current_user_id
            target = st.session_state.target_university
            already_joined = current_user_id in request.get("passengers", [])
            matches = request["destination"] == target
            can_respond = matches and request["free_seats"] > 0 and not already_joined

            if already_joined:
                st.caption("Вы записаны на эту поездку. Маршрут и чат доступны ниже.")
                if st.button(
                    "Отказаться от поездки",
                    key=f"cancel_join_{request['id']}_{current_user_id}",
                    use_container_width=True,
                    type="secondary",
                ):
                    if cancel_passenger_response(request, current_user_id):
                        st.success("Вы отказались от поездки. Место снова доступно другим пассажирам.")
                        st.rerun()
            else:
                if not matches:
                    st.caption(f"Не подходит: пункт назначения — {destination_label(request['destination'])}.")
                elif request["free_seats"] <= 0:
                    st.caption("Свободных мест нет.")

                if st.button(
                    "Откликнуться и открыть чат",
                    key=f"respond_{request['id']}_{current_user_id}",
                    disabled=not can_respond,
                    use_container_width=True,
                ):
                    chat_key = respond_to_request(request, current_user_id, target)
                    if chat_key:
                        st.session_state.last_response = chat_key
                        st.success("Отклик принят. Поездка добавлена в «Мои поездки».")
                        st.rerun()


def is_displayable_request(request: Dict) -> bool:
    """Не показывает повреждённые/пустые записи, оставшиеся от незавершённой публикации."""
    required_text = ("driver_id", "destination", "vehicle_make", "vehicle_color", "vehicle_plate")
    if any(not str(request.get(field, "")).strip() for field in required_text):
        return False
    try:
        coords = request.get("origin_coords")
        seats = int(request.get("free_seats", 0))
        # Заявка остаётся полноценной записью даже при нуле свободных мест:
        # уже записавшиеся пассажиры должны видеть свою поездку и маршрут.
        return bool(coords and len(coords) == 2 and seats >= 0 and request.get("destination_coords"))
    except (TypeError, ValueError):
        return False


def render_active_requests(passenger_view: bool = False) -> None:
    """Выводит только корректные активные заявки с понятным пустым состоянием."""
    requests = [r for r in st.session_state.active_requests
                if is_displayable_request(r) and not r.get("closed", False)
                and not is_request_expired(r)
                and (not passenger_view or (
                    int(r.get("free_seats", 0)) > 0
                    and st.session_state.current_user_id not in r.get("passengers", [])
                ))]
    if not requests:
        st.info("Активных заявок пока нет. Войдите в роль водителя и создайте первую заявку.")
        return

    # Новые заявки показываются первыми.
    for request in reversed(requests):
        render_request_card(request, passenger_view=passenger_view)


# ---------------------------------------------------------------------------
# 6. Компоненты интерфейса: чаты
# ---------------------------------------------------------------------------

def get_user_chats(user_id: str, role: str) -> List[str]:
    """Возвращает доступные диалоги; отменённые пассажиром скрывает только у него."""
    available = []
    for chat_key, participants in st.session_state.chat_participants.items():
        if role == "Водитель" and participants.get("driver_id") == user_id:
            available.append(chat_key)
        elif (role == "Пассажир"
              and participants.get("passenger_id") == user_id
              and not participants.get("cancelled", False)):
            available.append(chat_key)
    return available


def set_typing_status(chat_key: str, user_id: str, is_typing: bool) -> None:
    """Сохраняет общий статус набора текста для собеседника."""
    data = load_shared_data()
    typing = data.setdefault("typing", {})
    chat_typing = typing.setdefault(chat_key, {})
    if is_typing:
        chat_typing[user_id] = datetime.now().timestamp()
    else:
        chat_typing.pop(user_id, None)
    data["typing"] = typing
    try:
        temporary_file = DATA_FILE.with_suffix(".tmp")
        with temporary_file.open("w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
        temporary_file.replace(DATA_FILE)
    except OSError:
        pass


def on_chat_input_change(chat_key: str, user_id: str, input_key: str) -> None:
    set_typing_status(chat_key, user_id, bool(st.session_state.get(input_key, "").strip()))


def submit_chat_message(chat_key: str, role: str, user_id: str, input_key: str) -> None:
    """Отправляет сообщение и очищает поле ввода до следующей отрисовки."""
    new_text = str(st.session_state.get(input_key, ""))
    if new_text.strip():
        send_chat_message(chat_key, get_user_display_name(user_id), user_id, new_text)
    # Callback выполняется до повторной отрисовки Streamlit, поэтому поле
    # можно безопасно очистить здесь и сразу набирать следующее сообщение.
    st.session_state[input_key] = ""
    set_typing_status(chat_key, user_id, False)


def render_chat(chat_key: str, role: str) -> None:
    """Отображает сообщения и форму отправки."""
    participants = st.session_state.chat_participants.get(chat_key)
    if not participants:
        st.warning("Информация о чате не найдена.")
        return
    if role == "Пассажир" and participants.get("cancelled", False):
        st.info("Вы отказались от этой поездки. Чат скрыт; выберите другую заявку.")
        return

    request = find_request(participants["request_id"])
    if request:
        st.markdown(f"**Чат по заявке #{request['id']}** — {request['origin']} → {destination_label(request['destination'])}")

    other_id = participants["passenger_id"] if role == "Водитель" else participants["driver_id"]
    other_name = get_user_display_name(other_id)
    st.caption(f"Собеседник: **{other_name}**")
    messages = st.session_state.chats.get(chat_key, [])

    with st.container(height=420, border=True, key=f"chat_messages_{chat_key}"):
        for item in messages:
            is_system = item.get("sender_id") == "system"
            is_user = item.get("sender_id") == st.session_state.current_user_id
            bubble_class = "system" if is_system else ("mine" if is_user else "theirs")
            sender_id = str(item.get("sender_id", ""))
            sender_label = "Система" if is_system else (
                st.session_state.user_profiles.get(sender_id) or item.get("sender") or get_user_display_name(sender_id)
            )
            safe_sender = html.escape(str(sender_label))
            safe_text = html.escape(str(item.get("text", ""))).replace("\\n", "<br>")
            time_label = html.escape(str(item.get("time") or ""))
            st.markdown(
                f'<div class="message-row {bubble_class}"><div class="message-wrapper"><div class="message-bubble">'
                f'<div class="message-author">{safe_sender}</div>'
                f'<div class="message-text">{safe_text}</div>'
                f'<div class="message-time">{time_label}</div></div></div></div>',
                unsafe_allow_html=True,
            )
    # Плавно прокручиваем область переписки к последнему сообщению.
    st.components.v1.html(
        """<script>
        const doc = window.parent.document;
        const box = doc.querySelector('[class*="st-key-chat_messages_"]');
        if (box) box.scrollTo({top: box.scrollHeight, behavior: 'smooth'});
        </script>""",
        height=0,
    )

    typing_map = st.session_state.get("typing", {}).get(chat_key, {})
    typing_at = typing_map.get(other_id)
    if typing_at and datetime.now().timestamp() - typing_at < 6:
        st.markdown('<div class="typing-indicator">● собеседник печатает...</div>', unsafe_allow_html=True)

    input_key = f"chat_input_{chat_key}"
    # Форма с clear_on_submit надёжно очищает поле и на мобильных браузерах:
    # отправленное сообщение не остаётся в состоянии виджета Streamlit.
    with st.form(key=f"chat_form_{chat_key}", clear_on_submit=True):
        message_text = st.text_input(
            "Ваше сообщение", key=input_key, placeholder="Напишите сообщение...",
            label_visibility="collapsed",
        )
        submitted = st.form_submit_button(
            "Отправить", type="primary", use_container_width=True
        )
    if submitted and str(message_text or "").strip():
        send_chat_message(
            chat_key, get_user_display_name(st.session_state.current_user_id),
            st.session_state.current_user_id, str(message_text).strip()
        )
        set_typing_status(chat_key, st.session_state.current_user_id, False)
        st.rerun()


def render_chat_section() -> None:
    """Двухколоночный интерфейс: список диалогов слева, переписка справа."""
    role = st.session_state.current_role
    user_id = st.session_state.current_user_id
    chat_keys = get_user_chats(user_id, role)

    st.subheader("Сообщения")
    if not chat_keys:
        st.info(
            "Пока нет чатов. Пассажир может откликнуться на заявку водителя, "
            "после чего здесь появится диалог."
        )
        return

    selected_key = st.session_state.selected_chat_key
    if selected_key not in chat_keys:
        selected_key = chat_keys[0]
        st.session_state.selected_chat_key = selected_key

    left, right = st.columns([1, 2], gap="large")
    with left:
        st.markdown("#### Диалоги")
        for key in reversed(chat_keys):
            participants = st.session_state.chat_participants[key]
            request = find_request(participants["request_id"])
            route = (
                f"{request['origin']} → {destination_label(request['destination'])}"
                if request else f"Заявка #{participants['request_id']}"
            )
            other_id = participants["passenger_id"] if role == "Водитель" else participants["driver_id"]
            active = key == selected_key
            label = ("🟡 " if active else "⚪ ") + route
            if st.button(
                label, key=f"dialog_{role}_{user_id}_{key}",
                use_container_width=True,
                type="primary" if active else "secondary",
            ):
                st.session_state.selected_chat_key = key
                st.rerun()
            st.caption(f"Собеседник: {get_user_display_name(other_id)}")
    with right:
        render_chat(selected_key, role)


# ---------------------------------------------------------------------------
# Автоматическая синхронизация чатов между сессиями каждую секунду.
@st.fragment(run_every="1s")
def render_live_chat_section() -> None:
    refresh_shared_data()
    render_chat_section()


# 7. Экран водителя
# ---------------------------------------------------------------------------

# Разрешённые буквы российских регистрационных знаков (ГОСТ Р 50577).
RUSSIAN_PLATE_LETTERS = set("АВЕКМНОРСТУХ")


def normalize_plate_input() -> None:
    """Очищает единое поле номера по позициям российского госномера."""
    raw = str(st.session_state.get("driver_plate_input", "")).upper().replace("Ё", "Е").replace(" ", "").replace("-", "")
    lookalikes = {"A": "А", "B": "В", "E": "Е", "K": "К", "M": "М",
                  "H": "Н", "O": "О", "P": "Р", "C": "С", "T": "Т",
                  "Y": "У", "X": "Х"}
    raw = "".join(lookalikes.get(ch, ch) for ch in raw)
    result = []
    letter_positions = {0, 4, 5}
    for ch in raw:
        pos = len(result)
        if pos >= 9:
            break
        if pos in letter_positions:
            if ch in RUSSIAN_PLATE_LETTERS:
                result.append(ch)
        else:
            if ch in "0123456789":
                result.append(ch)
    st.session_state["driver_plate_input"] = "".join(result)


def current_plate_value() -> str:
    return str(st.session_state.get("driver_plate_input", ""))



def valid_russian_plate(value: str) -> bool:
    """Обычный частный знак РФ: А 000 АА 00 или А 000 АА 000."""
    import re
    return bool(re.fullmatch(r"[АВЕКМНОРСТУХ][0-9]{3}[АВЕКМНОРСТУХ]{2}[0-9]{2,3}", value))


def render_driver_page() -> None:
    """Показывает форму создания заявки водителя, список заявок и его чаты."""
    st.header("🚗 Режим водителя")
    st.caption("Маршрут начинается от вашего текущего местоположения. Выберите пункт назначения в Ростове-на-Дону.")

    driver_location = _gps_button_component(
        key="driver_gps_button",
        default=None,
    )
    gps_coords = None
    if isinstance(driver_location, dict):
        lat, lon = driver_location.get("latitude"), driver_location.get("longitude")
        if lat is not None and lon is not None:
            gps_coords = (float(lat), float(lon))
            st.success("Местоположение определено. Можно публиковать маршрут.")
    if gps_coords is None:
        st.info("Нажмите «Включить GPS» и разрешите браузеру доступ к геолокации. Сайт должен открываться по HTTPS.")

    # Одно поле госномера. Клиентский компонент фильтрует каждый вводимый символ
    # сразу, не дожидаясь Enter или потери фокуса.
    st.markdown("**Государственный номер (формат РФ)**")
    st.caption("Одна строка: буква, три цифры, две буквы и код региона (2–3 цифры). Неподходящие символы не вводятся.")
    component_value = _plate_component(
        value=str(st.session_state.get("driver_plate_input", "")),
        key="driver_plate_widget",
        default="",
    )
    if component_value is not None:
        st.session_state["driver_plate_input"] = str(component_value)
    vehicle_plate = current_plate_value()
    if vehicle_plate and not valid_russian_plate(vehicle_plate):
        st.caption("Продолжите ввод номера в формате А123ВС161.")

    active_driver_requests = [
        item for item in st.session_state.active_requests
        if str(item.get("driver_id")) == str(st.session_state.current_user_id)
        and not item.get("closed", False)
        and not is_request_expired(item)
    ]
    has_active_driver_request = bool(active_driver_requests)
    if has_active_driver_request:
        st.warning("У вас уже есть активная заявка. Закройте её в разделе «Ваши заявки», чтобы создать новую.")


    # Нативные выпадающие списки открывают системный список выбора,
    # не вызывая текстовую клавиатуру на мобильных устройствах.
    vehicle_brands = [
        "Acura", "Aixam", "Alfa Romeo", "Alpina", "Aston Martin", "Audi",
        "BAIC", "BAW", "Bentley", "BMW", "Brilliance", "Bugatti", "Buick", "BYD",
        "Cadillac", "Changan", "Chery", "Chevrolet", "Chrysler", "Citroën",
        "Dacia", "Daewoo", "Daihatsu", "Datsun", "Dodge", "Dongfeng", "DS Automobiles",
        "Exeed", "FAW", "Ferrari", "Fiat", "Fisker", "Ford", "Foton",
        "GAC", "Geely", "Genesis", "GMC", "Great Wall", "Haval", "Honda",
        "Hongqi", "Hummer", "Hyundai", "Infiniti", "Isuzu", "JAC", "Jaecoo",
        "Jaguar", "Jeep", "Jetour", "Jetta", "Kaiyi", "Kia", "Lamborghini",
        "Lancia", "Land Rover", "Leapmotor", "Lexus", "Lifan", "Lincoln",
        "Lotus", "Lucid", "Luxgen", "Lynk & Co", "Maserati", "Maybach",
        "Mazda", "McLaren", "Mercedes-Benz", "Mercury", "MG", "MINI",
        "Mitsubishi", " Москвич".strip(), "NIO", "Nissan", "Oldsmobile",
        "Opel", "Ora", "Oting", "Peugeot", "Plymouth", "Polestar", "Pontiac",
        "Porsche", "Proton", "RAM", "Ravon", "Renault", "Rimac", "Rivian",
        "Roewe", "Rolls-Royce", "Rover", "Saab", "Saturn", "Scion", "SEAT",
        "Seres", "Skoda", "Smart", "Soueast", "SsangYong", "Subaru", "Suzuki",
        "Tank", "Tesla", "Tianye", "Toyota", "Vauxhall", "Volkswagen", "Volvo",
        "Voyah", "Wey", "Xiaomi", "Xpeng", "Zeekr", "ZX",
        "Амберавто", "Аурус", "ВАЗ (LADA)", "ГАЗ", "ЗАЗ", "ЗИЛ", "ИЖ",
        "КАМАЗ", "ЛуАЗ", "Москвич", "ТагАЗ", "УАЗ"
    ]
    vehicle_brands = sorted(set(brand for brand in vehicle_brands if brand), key=str.casefold)
    vehicle_colors = [
        "Выберите цвет", "Белый", "Чёрный", "Серебристый", "Серый", "Красный",
        "Синий", "Голубой", "Зелёный", "Жёлтый", "Оранжевый", "Коричневый",
        "Бежевый", "Бордовый", "Фиолетовый", "Розовый", "Золотой",
        "Тёмно-синий", "Тёмно-зелёный", "Двухцветный", "Другой"
    ]

    destination_options = list(DESTINATIONS)
    saved_destination = st.session_state.get("driver_destination", DESTINATIONS[0])
    destination_index = destination_options.index(saved_destination) if saved_destination in destination_options else 0
    destination = native_select(
        "Куда едете?", destination_options,
        destination_options[destination_index], "driver_destination_select", destination_label,
    )
    st.session_state["driver_destination"] = destination

    saved_make = st.session_state.get("driver_vehicle_make", vehicle_brands[0])
    make_index = vehicle_brands.index(saved_make) if saved_make in vehicle_brands else 0
    vehicle_make = native_select(
        "Марка автомобиля", vehicle_brands,
        vehicle_brands[make_index], "driver_vehicle_make_select",
    )
    st.session_state["driver_vehicle_make"] = vehicle_make

    saved_color = st.session_state.get("driver_vehicle_color", vehicle_colors[0])
    color_index = vehicle_colors.index(saved_color) if saved_color in vehicle_colors else 0
    vehicle_color = native_select(
        "Цвет автомобиля", vehicle_colors,
        vehicle_colors[color_index], "driver_vehicle_color_select",
    )
    st.session_state["driver_vehicle_color"] = vehicle_color

    with st.form("create_request_form", clear_on_submit=False):
        free_seats = st.slider("Количество свободных мест", min_value=1, max_value=4, value=3)
        # Не отключаем кнопку по значениям полей формы: Streamlit передаёт их
        # на сервер только при submit, поэтому такая проверка до отправки
        # могла навсегда оставить кнопку неактивной.
        submitted = st.form_submit_button("Создать заявку", use_container_width=True, disabled=has_active_driver_request)

    if submitted:
        missing_fields = []
        if not vehicle_make.strip():
            missing_fields.append("марку автомобиля")
        if vehicle_color == "Выберите цвет":
            missing_fields.append("цвет автомобиля")
        if not valid_russian_plate(vehicle_plate):
            missing_fields.append("государственный номер: заполните все четыре части (например, А / 123 / ВС / 161)")
        if missing_fields:
            st.error("Заполните обязательные поля: " + ", ".join(missing_fields) + ".")
        elif gps_coords is None:
            st.error("Сначала определите местоположение в виджете геолокации выше и разрешите доступ браузеру. Затем нажмите «Создать заявку» ещё раз.")
        else:
            try:
                request = create_request(
                    driver_id=st.session_state.current_user_id,
                    origin_coords=gps_coords,
                    destination=destination,
                    free_seats=free_seats,
                    vehicle_make=vehicle_make,
                    vehicle_color=vehicle_color,
                    vehicle_plate=vehicle_plate,
                )
                if not request["road_route_found"]:
                    st.warning("Заявка создана, но сервис дорожных маршрутов временно недоступен. На карте показана прямая линия.")
                else:
                    st.success(f"Заявка #{request['id']} создана! Маршрут построен от вашего GPS до выбранного пункта.")
                st.session_state[f"show_map_{request['id']}"] = True
                st.rerun()
            except Exception as exc:
                st.error(f"Не удалось создать заявку: {exc}")


    st.divider()
    st.subheader("Ваши заявки")
    own_requests = [
        request
        for request in st.session_state.active_requests
        if request.get("driver_id") == st.session_state.current_user_id and is_displayable_request(request)
        and not request.get("closed", False)
    ]
    if not own_requests:
        st.info("Вы ещё не создали заявок.")
    else:
        for request in reversed(own_requests):
            render_request_card(request, passenger_view=False)
            if not request.get("closed", False):
                if st.button("Закрыть заявку", key=f"close_request_{request['id']}", type="secondary", use_container_width=True):
                    request["closed"] = True
                    request["closed_at"] = datetime.now().isoformat()
                    save_shared_data()
                    st.success("Заявка закрыта и больше не отображается пассажирам.")
                    st.rerun()

    st.divider()
    render_live_chat_section()


# ---------------------------------------------------------------------------
# 8. Экран пассажира
# ---------------------------------------------------------------------------

def render_passenger_page() -> None:
    """Позволяет выбрать университет, найти совпадающие поездки и открыть чат."""
    st.header("🧑‍🎓 Режим пассажира")

    if st.session_state.target_university not in DESTINATIONS:
        st.session_state.target_university = DESTINATIONS[0]

    st.session_state.target_university = st.selectbox(
        "Куда вы едете?",
        DESTINATIONS,
        index=DESTINATIONS.index(st.session_state.target_university),
        format_func=destination_label,
        key=f"target_university_{st.session_state.current_user_id}",
    )

    matching_count = sum(
        1
        for request in st.session_state.active_requests
        if not request.get("closed", False)
        and request["destination"] == st.session_state.target_university
        and request["free_seats"] > 0
    )
    st.caption(f"Подходящих заявок со свободными местами: {matching_count}")

    # Принятые поездки выводятся отдельно от открытой ленты.
    # Они остаются видимыми даже если последнее свободное место занято.
    my_trips = [
        r for r in st.session_state.active_requests
        if is_displayable_request(r)
        and not r.get("closed", False)
        and not is_request_expired(r)
        and st.session_state.current_user_id in r.get("passengers", [])
    ]
    st.subheader("Мои поездки")
    if my_trips:
        for trip in reversed(my_trips):
            render_request_card(trip, passenger_view=True)
    else:
        st.info("Вы пока не записаны ни на одну поездку.")

    st.subheader("Активные заявки водителей")
    if st.button("Обновить список заявок", key="refresh_passenger_requests"):
        refresh_shared_data()
        st.rerun()
    render_active_requests(passenger_view=True)

    st.divider()
    render_live_chat_section()


# ---------------------------------------------------------------------------
# 9. Главный интерфейс и выбор роли
# ---------------------------------------------------------------------------

LOGO_BASE64 = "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NVFXTjBhWFpwZEhraWZRPT0AAFEMFAAAAFNhbXN1bmdfQ2FwdHVyZV9JbmZvU2NyZWVuc2hvdAAAoQsYAAAAUGhvdG9FZGl0b3JfUmVfRWRpdF9EYXRheyJvcmlnaW5hbFBhdGgiOiJcL2RhdGFcL3NlY1wvcGhvdG9lZGl0b3JcLzBcL2YyMjY5MzMxOGIyYjcxZTZmZjEwYTU3YTIxNjRiOWIzYjc1OWI1OWZkYWE1NmYwMjdiYjMxOWYyZTFjZjBmMmFfMTExMzExMS5qcGciLCJyZXByZXNlbnRhdGl2ZUZyYW1lTG9jIjotMSwic3RhcnRNb3Rpb25WaWRlbyI6LTEsImVuZE1vdGlvblZpZGVvIjotMSwiaXNNb3Rpb25WaWRlb011dGUiOmZhbHNlLCJpc1RyaW1Nb3Rpb25WaWRlbyI6ZmFsc2UsImNsaXBJbmZvVmFsdWUiOiJ7XCJtQ2VudGVyWFwiOjAuNDk0ODAxMjUzMDgwMzY4MDQsXCJtQ2VudGVyWVwiOjAuNTA4NTcxMjY3MTI3OTkwNyxcIm1XaWR0aFwiOjAuOTE2NjUyNDQxMDI0NzgwMyxcIm1IZWlnaHRcIjowLjQyODc2OTY0ODA3NTEwMzc2LFwibVJvdGF0aW9uXCI6MCxcIm1Sb3RhdGVcIjowLFwibUhGbGlwXCI6MCxcIm1WRmxpcFwiOjAsXCJtUm90YXRpb25FZmZlY3RcIjowLFwibVJvdGF0ZUVmZmVjdFwiOjAsXCJtSEZsaXBFZmZlY3RcIjowLFwibVZGbGlwRWZmZWN0XCI6MCxcIm1Ib3pQZXJzcGVjdGl2ZVwiOjAsXCJtVmVyUGVyc3BlY3RpdmVcIjowfSIsInRvbmVWYWx1ZSI6IntcImJyaWdodG5lc3NcIjoxMDAsXCJleHBvc3VyZVwiOjEwMCxcImNvbnRyYXN0XCI6MTAwLFwic2F0dXJhdGlvblwiOjEwMCxcImh1ZVwiOjEwMCxcIndiTW9kZVwiOi0xLFwid2JUZW1wZXJhdHVyZVwiOjEwMCxcInRpbnRcIjoxMDAsXCJzaGFkb3dcIjoxMDAsXCJoaWdobGlnaHRcIjoxMDAsXCJsaWdodGJhbGFuY2VcIjoxMDAsXCJzaGFycG5lc3NcIjoxMDAsXCJkZWZpbml0aW9uXCI6MTAwLFwiaXNCcmlnaHRuZXNzSVBFXCI6ZmFsc2UsXCJpc0V4cG9zdXJlSVBFXCI6ZmFsc2UsXCJpc0NvbnRyYXN0SVBFXCI6ZmFsc2UsXCJpc1NhdHVyYXRpb25JUEVcIjpmYWxzZX0iLCJlZmZlY3RWYWx1ZSI6IntcImZpbHRlckluZGljYXRpb25cIjo0MDk3LFwiYWxwaGFWYWx1ZVwiOjEwMCxcImZpbHRlclR5cGVcIjowfSIsInBvcnRyYWl0RWZmZWN0VmFsdWUiOiJ7XCJlZmZlY3RJZFwiOi0xLFwiZWZmZWN0TGV2ZWxcIjotMSxcImV4aWZSb3RhdGlvblwiOjAsXCJsaWdodExldmVsXCI6MCxcInRvdWNoWFwiOjAsXCJ0b3VjaFlcIjowLFwicmVmb2N1c1hcIjotMSxcInJlZm9jdXNZXCI6LTEsXCJlZmZlY3RJZE9yaWdpbmFsXCI6LTEsXCJlZmZlY3RMZXZlbE9yaWdpbmFsXCI6LTEsXCJsaWdodExldmVsT3JpZ2luYWxcIjotMSxcInRvdWNoWE9yaWdpbmFsXCI6MCxcInRvdWNoWU9yaWdpbmFsXCI6MCxcInJlZm9jdXNYT3JpZ2luYWxcIjotMSxcInJlZm9jdXNZT3JpZ2luYWxcIjotMSxcIndhdGVyTWFya1JlbW92ZWRcIjpmYWxzZSxcIndhdGVyTWFya1JlbW92ZWRPcmlnaW5hbFwiOmZhbHNlfSIsImlzQmxlbmRpbmciOnRydWUsImlzTm90UmVFZGl0IjpmYWxzZSwic2VwVmVyc2lvbiI6IjE4MDAwMCIsIm5kZVZlcnNpb24iOjEsInJlU2l6ZSI6NCwiaXNTY2FsZUFJIjpmYWxzZSwicm90YXRpb24iOjEsImFkanVzdG1lbnRWYWx1ZSI6IntcIm1Dcm9wU3RhdGVcIjoxMzEwNzZ9IiwiaXNBcHBseVNoYXBlQ29ycmVjdGlvbiI6ZmFsc2UsImlzTmV3UmVFZGl0T25seSI6ZmFsc2UsImlzRGVjb1JlRWRpdE9ubHkiOmZhbHNlLCJpc0FJRmlsdGVyUmVFZGl0T25seSI6ZmFsc2UsImlzU1BlblNES09ubHkiOmZhbHNlLCJpc0FscGhhSW1hZ2UiOmZhbHNlfQAAoQsWAAAAT3JpZ2luYWxfUGF0aF9IYXNoX0tleTZmNTFjZDBkYTdiODdlZjJjNDQzYTVkZDhkYjQ2NGQwY2QxOTZkMDNiOWE4YmMxZDhmYmIzMTE0ZDM3ZjJhMTcvMTExMzExMQAAUQscAAAASW50ZWxsaWdlbnRfUGhvdG9FZGl0b3JfRGF0YUlQRV9Jc19Ob3RfQXBwbGllZFNFRkhrAAAABQAAAAAAoQ0VCAAAmQAAAAAAUQx8BwAAJgAAAAAAoQtWBwAAugYAAAAAoQucAAAAZgAAAAAAUQs2AAAANgAAAEgAAABTRUZU"


def inject_brand_styles() -> None:
    st.markdown("""
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Montserrat:wght@400;500;600;700;800;900&display=swap');
    :root { --brand-blue:#0875D1; --brand-deep:#0754A6; --brand-yellow:#FFD51E; }
    html, body, [class*="css"] { font-family:'Montserrat',sans-serif; }
    .stApp { background:linear-gradient(145deg,#0875D1 0%,#0868BE 52%,#0754A6 100%); }
    [data-testid="stHeader"] { background:transparent; }
    [data-testid="stSidebar"] { background:#064F9C; border-right:1px solid rgba(255,255,255,.18); }
    [data-testid="stSidebar"] * { color:#fff !important; }
    h1,h2,h3,p,label,.stMarkdown { color:#fff; }
    div.stButton > button, div.stFormSubmitButton > button {
      background:#FFD51E; color:#064F9C; border:0; border-radius:12px;
      font-weight:800; min-height:44px; transition:all .18s ease;
    }
    div.stButton > button:hover, div.stFormSubmitButton > button:hover {
      background:#ffe45c; color:#043D78; transform:translateY(-1px);
    }
    input, textarea, [data-baseweb="select"] > div { border-radius:12px !important; }
    [data-testid="stExpander"] { background:rgba(255,255,255,.08); border-radius:14px; }
    .brand-header { display:flex; align-items:center; gap:15px; padding:10px 0 22px; }
    .brand-header img { width:74px; height:74px; object-fit:cover; border-radius:16px;
      border:2px solid rgba(255,255,255,.75); box-shadow:0 8px 24px rgba(0,0,0,.18); }
    .brand-name { color:#fff; font-size:clamp(24px,4vw,34px); font-weight:900;
      letter-spacing:-1px; line-height:1.05; }
    .brand-subtitle { color:#ffe45c; font-size:12px; font-weight:700; margin-top:6px; }
    .message-row { display:flex; width:100%; margin:9px 0; }
    .message-row.mine { justify-content:flex-end; }
    .message-row.theirs { justify-content:flex-start; }
    .message-row.system { justify-content:center; }
    .message-bubble { max-width:82%; padding:10px 14px; border-radius:16px;
      box-shadow:0 3px 10px rgba(0,0,0,.10); overflow-wrap:anywhere; }
    .mine .message-bubble { background:#FFD51E; color:#073F7B; border-bottom-right-radius:5px; }
    .theirs .message-bubble { background:#fff; color:#17324d; border-bottom-left-radius:5px; }
    .system .message-bubble { background:rgba(255,255,255,.18); color:#fff; font-size:12px; }
    .message-author { font-size:11px; font-weight:800; opacity:.78; margin-bottom:4px; }
    .message-text { font-size:14px; line-height:1.45; white-space:normal; }
    .message-time { font-size:10px; text-align:right; opacity:.65; margin-top:5px; }
    .typing-indicator { color:#ffe45c; font-size:12px; padding:5px 8px; font-style:italic; }
    @media(max-width:700px) {
      .brand-header img { width:58px; height:58px; }
      .message-bubble { max-width:92%; }
    }

    /* ================================================================
       КРИТИЧЕСКИЕ ПРАВКИ КОНТРАСТНОСТИ И ЧИТАЕМОСТИ
       ================================================================ */
    :root {
      --contrast-ink: #07182b;
      --contrast-white: #ffffff;
      --contrast-panel: rgba(3, 20, 42, .88);
      --contrast-panel-light: rgba(255, 255, 255, .96);
      --contrast-yellow: #FFD51E;
    }

    /* Шапка отделена от яркого фона; текст остаётся читаемым поверх градиента. */
    [data-testid="stHeader"] {
      background: rgba(2, 25, 55, .72) !important;
      backdrop-filter: blur(5px) brightness(.78);
      -webkit-backdrop-filter: blur(5px) brightness(.78);
    }
    .brand-header {
      background: rgba(2, 25, 55, .72);
      border: 1px solid rgba(255,255,255,.22);
      border-radius: 18px;
      padding: 12px 16px;
      margin: 4px 0 18px;
      box-shadow: 0 8px 24px rgba(0,0,0,.24);
      backdrop-filter: blur(5px);
      -webkit-backdrop-filter: blur(5px);
    }

    /* Обводка заголовков, навигации, кнопок и имён. */
    h1, h2, h3, h4, h5, h6,
    .brand-name, .brand-subtitle,
    [data-testid="stSidebar"] a,
    [data-testid="stSidebar"] button,
    div.stButton > button,
    div.stFormSubmitButton > button,
    .message-author,
    .typing-indicator {
      -webkit-text-stroke: 1px #000;
      text-shadow: 0 1px 2px rgba(0,0,0,.95), 0 0 4px rgba(0,0,0,.72);
      paint-order: stroke fill;
    }

    /* Общий текст на синем фоне: белый с тёмной мягкой тенью. */
    [data-testid="stAppViewContainer"] .main,
    [data-testid="stAppViewContainer"] .main p,
    [data-testid="stAppViewContainer"] .main label,
    [data-testid="stAppViewContainer"] .main [data-testid="stCaptionContainer"],
    [data-testid="stSidebar"] p,
    [data-testid="stSidebar"] label,
    [data-testid="stSidebar"] [data-testid="stCaptionContainer"] {
      color: #fff !important;
      text-shadow: 0 1px 2px rgba(0,0,0,.9), 0 0 5px rgba(0,0,0,.55);
    }

    /* Кнопки: тёмный текст на жёлтом, с чёрным контуром и чёткой границей. */
    div.stButton > button, div.stFormSubmitButton > button,
    [data-testid="stSidebar"] button {
      color: #07182b !important;
      -webkit-text-stroke: .65px #000;
      text-shadow: 0 1px 1px rgba(255,255,255,.22);
      border: 2px solid #07182b !important;
      box-shadow: 0 3px 0 rgba(0,0,0,.38), 0 5px 14px rgba(0,0,0,.2);
    }
    div.stButton > button:focus-visible,
    div.stFormSubmitButton > button:focus-visible {
      outline: 3px solid #fff !important;
      outline-offset: 3px;
    }

    /* Сообщения: непрозрачные контрастные плашки — контур не единственный
       способ различить текст на ярком фоне. */
    .message-bubble {
      border: 2px solid rgba(0,0,0,.82);
      box-shadow: 0 4px 14px rgba(0,0,0,.42);
      backdrop-filter: blur(3px);
      -webkit-backdrop-filter: blur(3px);
    }
    .mine .message-bubble {
      background: rgba(255, 213, 30, .98) !important;
      color: #07182b !important;
      border-color: #07182b;
    }
    .theirs .message-bubble {
      background: var(--contrast-panel-light) !important;
      color: #07182b !important;
      border-color: #07182b;
    }
    .system .message-bubble {
      background: var(--contrast-panel) !important;
      color: #fff !important;
      border-color: rgba(255,255,255,.9);
    }
    .message-author {
      color: inherit !important;
      opacity: 1 !important;
      font-size: 12px;
      font-weight: 900;
      -webkit-text-stroke: .7px #000;
      text-shadow: 0 1px 2px rgba(0,0,0,.9), 0 0 4px rgba(0,0,0,.7);
    }
    .message-text {
      color: inherit !important;
      font-size: 14px;
      font-weight: 600;
      line-height: 1.5;
      text-shadow: 0 0 4px rgba(0,0,0,.8), 0 0 8px rgba(0,0,0,.6);
    }
    .mine .message-text, .theirs .message-text {
      /* Тёмный текст на светлых пузырях: лёгкая белая подложка тени
         сохраняет резкость, не ухудшая контраст. */
      text-shadow: 0 1px 1px rgba(255,255,255,.55), 0 0 2px rgba(255,255,255,.35);
    }
    .system .message-text {
      color: #fff !important;
      text-shadow: 0 0 4px rgba(0,0,0,.95), 0 0 8px rgba(0,0,0,.8);
    }
    .message-time {
      color: inherit !important;
      opacity: 1 !important;
      font-size: 11px;
      font-weight: 800;
      text-shadow: 0 1px 2px rgba(255,255,255,.65);
    }
    .system .message-time {
      color: #fff !important;
      text-shadow: 0 1px 3px #000;
    }
    .typing-indicator {
      display: inline-block;
      background: rgba(0,0,0,.78);
      color: #fff !important;
      border: 1px solid rgba(255,255,255,.75);
      border-radius: 10px;
      padding: 7px 11px;
      font-weight: 800;
    }

    /* Поля ввода, выпадающие списки и системные уведомления. */
    [data-testid="stTextInput"] input,
    [data-testid="stTextArea"] textarea,
    [data-baseweb="select"] input {
      background: #fff !important;
      color: #07182b !important;
      -webkit-text-fill-color: #07182b !important;
      border: 2px solid #07182b !important;
      font-weight: 600 !important;
    }
    [data-testid="stTextInput"] input::placeholder,
    [data-testid="stTextArea"] textarea::placeholder {
      color: #435268 !important;
      -webkit-text-fill-color: #435268 !important;
      opacity: 1 !important;
    }
    [data-testid="stAlert"] {
      background: rgba(255,255,255,.96) !important;
      border: 2px solid #07182b !important;
      border-radius: 12px;
      box-shadow: 0 4px 12px rgba(0,0,0,.25);
    }
    [data-testid="stAlert"] * {
      color: #07182b !important;
      -webkit-text-stroke: 0 !important;
      text-shadow: none !important;
      font-weight: 600;
    }
    [data-testid="stExpander"] {
      background: rgba(0,0,0,.42) !important;
      border: 1px solid rgba(255,255,255,.55) !important;
    }
    [data-testid="stExpander"] summary,
    [data-testid="stExpander"] summary * {
      color: #fff !important;
      text-shadow: 0 1px 3px #000;
    }

    @media (max-width:700px) {
      .brand-header { gap: 10px; padding: 10px 12px; }
      .brand-name { font-size: clamp(21px, 6vw, 28px); }
      .brand-subtitle { font-size: 10px; }
      .message-bubble { max-width: 94%; padding: 10px 12px; }
      .message-text { font-size: 14px; }
      .message-time { font-size: 11px; }
    }
    @media (prefers-reduced-motion: reduce) {
      *, *::before, *::after { transition-duration: .01ms !important; }
    }

    /* Единые высококонтрастные стили для всех элементов управления-кнопок. */
    button,
    input[type="button"],
    input[type="submit"],
    input[type="reset"],
    [role="button"],
    div.stButton > button,
    div.stFormSubmitButton > button,
    [data-testid="stSidebar"] button {
      background: #007bff !important;
      color: #ffffff !important;
      -webkit-text-fill-color: #ffffff !important;
      -webkit-text-stroke: 1.5px #000000 !important;
      text-shadow: 0 0 3px rgba(0,0,0,0.9) !important;
      border: 2px solid #000000 !important;
      border-radius: 8px !important;
      padding: 12px 24px !important;
      font-weight: 700 !important;
      box-shadow: 0 2px 4px rgba(0,0,0,0.3) !important;
      cursor: pointer !important;
      transition: all 0.2s ease !important;
    }

    button:hover:not(:disabled):not([aria-disabled="true"]):not([aria-pressed="true"]):not([aria-selected="true"]),
    input[type="button"]:hover:not(:disabled),
    input[type="submit"]:hover:not(:disabled),
    input[type="reset"]:hover:not(:disabled),
    [role="button"]:hover:not([aria-disabled="true"]):not([aria-pressed="true"]):not([aria-selected="true"]),
    div.stButton > button:hover:not(:disabled):not([aria-pressed="true"]):not([aria-selected="true"]),
    div.stFormSubmitButton > button:hover:not(:disabled) {
      background: #3399ff !important;
      cursor: pointer !important;
    }

    button:disabled,
    button[disabled],
    button[aria-disabled="true"],
    button[aria-pressed="true"],
    button[aria-selected="true"],
    input[type="button"]:disabled,
    input[type="submit"]:disabled,
    input[type="reset"]:disabled,
    [role="button"][aria-disabled="true"],
    [role="button"][aria-pressed="true"],
    [role="button"][aria-selected="true"],
    div.stButton > button:disabled,
    div.stButton > button[aria-pressed="true"],
    div.stButton > button[aria-selected="true"],
    div.stFormSubmitButton > button:disabled {
      background: #003366 !important;
      color: #cccccc !important;
      -webkit-text-fill-color: #cccccc !important;
      -webkit-text-stroke: 1px #000000 !important;
      text-shadow: 0 0 3px rgba(0,0,0,0.9) !important;
      border: 2px solid #333333 !important;
      box-shadow: none !important;
      cursor: not-allowed !important;
    }

    button:disabled:hover,
    button[aria-disabled="true"]:hover,
    button[aria-pressed="true"]:hover,
    button[aria-selected="true"]:hover,
    input[type="button"]:disabled:hover,
    input[type="submit"]:disabled:hover,
    input[type="reset"]:disabled:hover,
    [role="button"][aria-disabled="true"]:hover,
    [role="button"][aria-pressed="true"]:hover,
    [role="button"][aria-selected="true"]:hover {
      background: #003366 !important;
      box-shadow: none !important;
      cursor: not-allowed !important;
    }

    /* Глобальная читаемость букв: не затрагиваем SVG, логотипы и декоративные иконки. */
    :where(h1,h2,h3,h4,h5,h6,p,a,button,label,li,span,strong,em,b,i,small,
      blockquote,figcaption,legend,summary,th,td,dt,dd,code,pre,
      [data-testid="stMarkdownContainer"], [data-testid="stCaptionContainer"],
      .message-author,.message-text,.message-time,.typing-indicator,.brand-name,.brand-subtitle) {
      -webkit-text-stroke: 1px #000 !important;
      text-shadow: 0 0 1px #000, 0 0 1px #000 !important;
    }
    :where(small,.message-author,.message-time,.brand-subtitle,.typing-indicator,
      [data-testid="stCaptionContainer"]) {
      -webkit-text-stroke-width: .5px !important;
    }
    :where(svg,svg *,img,.brand-header img,.leaflet-marker-icon,.leaflet-control,
      .leaflet-control *, .brand-pin,.brand-pin *) {
      -webkit-text-stroke: 0 !important;
      text-shadow: none !important;
    }
    .brand-header { background: rgba(0,0,0,.4); backdrop-filter: blur(10px); -webkit-backdrop-filter: blur(10px); border-radius: 14px; padding: 12px 16px 20px; }
    .message-wrapper { background: rgba(255,255,255,.9); padding: 10px 15px; border-radius: 12px; margin-bottom: 8px; backdrop-filter: blur(3px); -webkit-backdrop-filter: blur(3px); max-width: 86%; box-sizing: border-box; }
    .message-row.mine .message-wrapper { margin-left: auto; background: rgba(255,255,255,.92); }
    .message-row.theirs .message-wrapper { margin-right: auto; background: rgba(255,255,255,.92); }
    .message-row.system .message-wrapper { margin-left: auto; margin-right: auto; background: rgba(0,0,0,.7); }
    .message-wrapper .message-bubble { max-width: 100%; padding: 0; background: transparent !important; border: 0 !important; box-shadow: none !important; backdrop-filter: none; }
    .message-wrapper .message-author,.message-wrapper .message-text,.message-wrapper .message-time { color: #000 !important; }
    .message-row.system .message-wrapper .message-author,.message-row.system .message-wrapper .message-text,.message-row.system .message-wrapper .message-time { color: #fff !important; }

    /* Финальная коррекция читаемости: убираем чёрную обводку с обычных букв.
       Толстая обводка смешивалась с заливкой и делала текст визуально нечётким. */
    :where(h1,h2,h3,h4,h5,h6,p,a,button,label,li,span,strong,em,b,i,small,
      blockquote,figcaption,legend,summary,th,td,dt,dd,code,pre,
      [data-testid="stMarkdownContainer"], [data-testid="stCaptionContainer"],
      [data-testid="stSidebar"], [data-testid="stSidebar"] *,
      .message-author,.message-text,.message-time,.typing-indicator,.brand-name,.brand-subtitle) {
      -webkit-text-stroke: 0 !important;
      text-shadow: none !important;
      paint-order: normal !important;
    }
    /* Контраст обеспечивается цветом и фоном, а не обводкой букв. */
    [data-testid="stSidebar"] *,
    [data-testid="stAppViewContainer"] .main,
    [data-testid="stAppViewContainer"] .main p,
    [data-testid="stAppViewContainer"] .main label,
    [data-testid="stAppViewContainer"] .main [data-testid="stCaptionContainer"] {
      color: #fff;
    }
    .brand-name { color: #fff !important; }
    .brand-subtitle { color: #ffe45c !important; }
    div.stButton > button, div.stFormSubmitButton > button,
    [data-testid="stSidebar"] button,
    button, input[type="button"], input[type="submit"], input[type="reset"] {
      -webkit-text-stroke: 0 !important;
      text-shadow: none !important;
      font-weight: 700;
    }
    .message-wrapper .message-author,.message-wrapper .message-text,.message-wrapper .message-time {
      color: #000 !important;
    }
    .message-row.system .message-wrapper .message-author,
    .message-row.system .message-wrapper .message-text,
    .message-row.system .message-wrapper .message-time { color: #fff !important; }
    @media(max-width:700px) { .message-wrapper { max-width: 96%; padding: 10px 12px; } }

    /* Mobile-first polish */
    [data-testid="stAppViewContainer"] .main .block-container {max-width:1100px;padding-top:1.2rem;padding-bottom:5rem;padding-left:clamp(1rem,3vw,2rem);padding-right:clamp(1rem,3vw,2rem)}
    [data-testid="stSidebar"] {min-width:260px}
    div.stButton>button,div.stFormSubmitButton>button {min-height:46px;border-radius:13px!important;font-size:15px!important;padding:10px 16px!important}
    [data-testid="stVerticalBlockBorderWrapper"] {border-radius:16px!important;border-color:rgba(148,163,184,.35)!important}
    [data-testid="stTextInput"] input,[data-baseweb="select"]>div {min-height:46px;border-radius:12px!important}
    h1,h2,h3 {letter-spacing:-.025em}
    @media(max-width:700px){[data-testid="stAppViewContainer"] .main .block-container{padding:1rem .75rem 4rem}.brand-header{padding:10px 12px}.brand-name{font-size:23px}.brand-subtitle{font-size:11px} [data-testid="stHorizontalBlock"]{gap:.65rem} [data-testid="stSidebar"]{min-width:0}}
    </style>
    """, unsafe_allow_html=True)


def render_brand_header() -> None:
    st.markdown(
        f'<div class="brand-header"><img id="01a1edf9-ee93-75ca-a8d9-6c68dd70fe22" '
        f'alt="Logo" src="data:image/jpeg;base64,{LOGO_BASE64}">'
        f'<div><div class="brand-name">Ride Sharing</div>'
        f'<div class="brand-subtitle">Би Би Дон · Совместные поездки студентов</div></div></div>',
        unsafe_allow_html=True,
    )


def render_sidebar() -> None:
    """Отображает информацию о пользователе и позволяет сменить роль/ID."""
    with st.sidebar:
        st.title("🚘 Ride Sharing")
        st.caption("Совместные поездки для студентов")
        st.markdown("---")
        st.write(f"**Ваш ID:** `{st.session_state.current_user_id}`")
        st.write(f"**Роль:** {st.session_state.current_role or 'не выбрана'}")
        profile_widget_key = f"profile_name_input_{st.session_state.current_user_id}"
        if profile_widget_key not in st.session_state:
            st.session_state[profile_widget_key] = st.session_state.user_profiles.get(st.session_state.current_user_id, "")
        st.markdown("**Имя в профиле**")
        st.caption("Это имя увидят другие участники в чате. Измените его здесь — сохранение произойдёт автоматически.")
        st.text_input(
            "Имя для чата",
            key=profile_widget_key,
            placeholder="Например, Алексей",
            max_chars=40,
            label_visibility="collapsed",
            on_change=save_current_user_profile,
            args=(st.session_state.current_user_id, profile_widget_key),
        )
        if st.session_state.current_user_id not in st.session_state.user_profiles:
            st.caption("Укажите имя — оно будет видно собеседнику вместо ID.")
        if st.button("Выйти из аккаунта", use_container_width=True):
            st.session_state.authenticated = False
            st.session_state.current_role = None
            try:
                st.session_state.cookie_controller.remove(AUTH_COOKIE_NAME)
            except Exception:
                pass
            st.rerun()
        if st.button("Сменить пользователя", use_container_width=True):
            st.session_state.current_user_id = create_user_id()
            st.session_state.current_role = None
            st.session_state.selected_chat_key = None
            try:
                st.query_params["uid"] = st.session_state.current_user_id
                st.query_params.pop("role", None)
            except Exception:
                pass
            st.rerun()


def main() -> None:
    """Точка входа: инициализирует состояние и показывает экран выбранной роли."""
    st.set_page_config(
        page_title="Ride Sharing",
        page_icon="🚗",
        layout="wide",
    )
    inject_brand_styles()
    initialize_state()
    if CookieController is None:
        st.error("Не установлен модуль cookies. Обновите зависимости приложения.")
        return
    cookies = CookieController(key="ridesharing_auth_cookie")
    st.session_state.cookie_controller = cookies
    restore_auth_session(cookies)
    render_brand_header()
    if not render_auth_gate(cookies):
        return
    refresh_shared_data()
    render_sidebar()

    if st.session_state.current_role is None:
        st.subheader("Выберите роль")
        left, right = st.columns(2)
        with left:
            st.markdown("### 🚗 Я водитель")
            st.write("Создайте маршрут и предложите свободные места студентам.")
            if st.button("Продолжить как водитель", use_container_width=True):
                st.session_state.current_role = "Водитель"
                try:
                    st.query_params["role"] = "driver"
                except Exception:
                    pass
                st.rerun()
        with right:
            st.markdown("### 🧑‍🎓 Я пассажир")
            st.write("Выберите пункт назначения, найдите подходящую поездку и свяжитесь с водителем.")
            if st.button("Продолжить как пассажир", use_container_width=True):
                st.session_state.current_role = "Пассажир"
                try:
                    st.query_params["role"] = "passenger"
                except Exception:
                    pass
                st.rerun()
        return

    if st.session_state.current_role == "Водитель":
        render_driver_page()
    else:
        render_passenger_page()


if __name__ == "__main__":
    main()
