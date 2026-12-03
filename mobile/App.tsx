import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  AppState,
  FlatList,
  Image,
  Platform,
  Pressable,
  SafeAreaView,
  ScrollView,
  StatusBar,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import AsyncStorage from "@react-native-async-storage/async-storage";
import Constants from "expo-constants";
import * as Device from "expo-device";
import * as Notifications from "expo-notifications";

type HsDetail = {
  side?: string;
  swing?: number;
  right?: number;
  neck?: number;
  head?: number;
  extreme?: number;
  strict?: boolean;
};

type AlertItem = {
  id: string;
  symbol: string;
  kind: string;
  reason: string;
  bar_time: string;
  created_at: string;
  read: boolean;
  extra?: {
    duration?: string;
    name?: string;
    display?: string;
    code?: string;
    duration_sec?: number;
    provisional?: boolean;
    strict?: boolean;
    conflict?: boolean;
    daily_brief?: boolean;
    daily_brief_priority?: boolean;
    daily_brief_note?: string;
    tf_conflict?: TfConflict;
    detail?: HsDetail;
  };
};

type BriefItem = {
  raw: string;
  names: string[];
  product_codes: string[];
  direction: string;
  direction_text: string;
  pattern: string;
  pattern_text: string;
  duration?: string | null;
  forming?: boolean;
  priority?: boolean;
  note?: string;
  ok?: boolean;
  error?: string;
};

type BriefMatch = {
  alert_id: string;
  symbol: string;
  name: string;
  kind: string;
  duration?: string;
  bar_time?: string;
  reason?: string;
  priority?: boolean;
  forming?: boolean;
  brief_note?: string;
  direction_text?: string;
  pattern_text?: string;
  matched_at?: string;
};

type BriefData = {
  day: string;
  text: string;
  items: BriefItem[];
  updated_at?: string;
  window_open?: boolean;
  match_after?: string;
  matches: BriefMatch[];
  message?: string;
};

// 服务端 core/tf_conflict.py 的 verdict：action 是 allow / downgrade / block
type TfConflictLarge = {
  duration_sec?: number;
  pattern?: string;
  direction?: string;
  head?: number;
  neck?: number;
  status?: string;
  breakout?: boolean;
};

type TfConflict = {
  action?: string;
  weight?: number;
  reason?: string;
  large?: TfConflictLarge[];
};

type ExecutionTrade = {
  id: number;
  name: string;
  symbol: string;
  duration: string;
  side_text: string;
  kind: string;
  status: string;
  open_time_bj: string;
  open_price: number;
  lots: number;
  margin: number;
  fee_open: number;
  fee_close: number | null;
  tp_price: number;
  sl_price: number;
  last_price: number | null;
  close_time_bj?: string | null;
  close_price: number | null;
  close_reason: string | null;
  net_pnl: number | null;
  unrealized: number | null;
  note: string;
};

type ExecutionDetail = {
  opened: boolean;
  trade: ExecutionTrade | null;
  note: string;
};

type BoardTrade = {
  id: number;
  name: string;
  symbol: string;
  duration: string;
  side_text: string;
  mark: string;
  can_close?: boolean;
  open_time: string;
  close_time: string | null;
  open_price: number;
  close_price: number | null;
  last_price?: number | null;
  lots: number;
  fee_open: number;
  net_pnl: number | null;
  unrealized?: number | null;
  close_reason: string | null;
  tp_price: number;
  sl_price: number;
};

type BoardData = {
  today: string;
  date: string;
  days: string[];
  summary: {
    opened: number;
    closed: number;
    wins: number;
    losses: number;
    win_rate: number | null;
    net_pnl: number;
    fee: number;
    equity: number | null;
    unrealized: number | null;
    open_positions: number | null;
    is_today: boolean;
  };
  trades: BoardTrade[];
};

const STORAGE_API = "fq_api_base";
const DEFAULT_API = "http://127.0.0.1:8000";
// 告警列表的周期筛选，"" 表示全部；与后端 DURATION_LABELS 的标签一致
const TF_CHIPS = ["", "1m", "5m", "30m", "1h", "2h", "1d"];

// 与后端 paper_trade.MAX_LOTS 同值：超了服务端只会静默截到 8，先在 App 里拦住给中文提示
const MAX_MANUAL_LOTS = 8;

// 告警页共用一套列表：全部 / 抢跑 / 严格 / 超严格 / 冲突
type AlertMode = "alerts" | "prov" | "strict" | "super" | "conf";

const MODE_QUERY: Record<AlertMode, string> = {
  alerts: "",
  prov: "&provisional=1",
  strict: "&strict=1",
  super: "&super_strict=1",
  conf: "&conflict=1",
};

const TF_TEXT: Record<number, string> = {
  60: "1m",
  300: "5m",
  1800: "30m",
  3600: "1h",
  7200: "2h",
  86400: "1d",
};

Notifications.setNotificationHandler({
  handleNotification: async () => ({
    shouldShowAlert: true,
    shouldPlaySound: true,
    shouldSetBadge: false,
    shouldShowBanner: true,
    shouldShowList: true,
  }),
});

function productNameFromSymbol(symbol: string): string {
  const raw = symbol.includes("@") ? symbol.split("@")[1] : symbol;
  const code = (raw.includes(".") ? raw.split(".")[1] : raw).replace(/\d+$/, "");
  const map: Record<string, string> = {
    wr: "线材",
    ni: "沪镍",
    ec: "集运欧线",
    lc: "碳酸锂",
    fu: "燃料油",
    eg: "乙二醇",
    lu: "低硫燃油",
    rb: "螺纹钢",
    au: "黄金",
    ag: "白银",
    cu: "沪铜",
    al: "沪铝",
    zn: "沪锌",
    pb: "沪铅",
    sn: "沪锡",
    ru: "橡胶",
    bu: "沥青",
    sp: "纸浆",
    ss: "不锈钢",
    hc: "热卷",
    sc: "原油",
    nr: "20号胶",
    bc: "国际铜",
    i: "铁矿石",
    j: "焦炭",
    jm: "焦煤",
    m: "豆粕",
    y: "豆油",
    p: "棕榈油",
    l: "塑料",
    v: "PVC",
    pp: "聚丙烯",
    pg: "LPG",
    jd: "鸡蛋",
    lh: "生猪",
    si: "工业硅",
    ps: "多晶硅",
    MA: "甲醇",
    TA: "PTA",
    SA: "纯碱",
    FG: "玻璃",
    SR: "白糖",
    CF: "棉花",
    RM: "菜粕",
    OI: "菜油",
    AP: "苹果",
    CJ: "红枣",
    SF: "硅铁",
    SM: "锰硅",
    FG: "玻璃",
  };
  const name = map[code] || map[code.toLowerCase()] || map[code.toUpperCase()] || code;
  return symbol.startsWith("KQ.m@") ? `${name}主连` : name;
}

async function ensureNotifyPermission(): Promise<boolean> {
  if (Platform.OS === "android") {
    await Notifications.setNotificationChannelAsync("alerts", {
      name: "形态告警",
      importance: Notifications.AndroidImportance.MAX,
      vibrationPattern: [0, 250, 250, 250],
      lightColor: "#E8B86D",
    });
  }
  const { status: existing } = await Notifications.getPermissionsAsync();
  let finalStatus = existing;
  if (existing !== "granted") {
    const { status } = await Notifications.requestPermissionsAsync();
    finalStatus = status;
  }
  return finalStatus === "granted";
}

function alertTitle(item: AlertItem): string {
  const code = item.extra?.code || item.symbol;
  const name = item.extra?.name || productNameFromSymbol(code);
  const duration = item.extra?.duration ? ` · ${item.extra.duration}` : "";
  return `${name}${duration} · ${item.kind}`;
}

async function showLocalAlerts(items: AlertItem[]): Promise<void> {
  const shown = items.slice(0, 5);
  for (const item of shown) {
    await Notifications.scheduleNotificationAsync({
      content: {
        title: alertTitle(item),
        body: item.reason,
        sound: "default",
        data: { id: item.id },
      },
      trigger: null,
    });
  }
  const rest = items.length - shown.length;
  if (rest > 0) {
    await Notifications.scheduleNotificationAsync({
      content: {
        title: "期货形态告警",
        body: `另有 ${rest} 条新告警，打开 App 查看`,
        sound: "default",
      },
      trigger: null,
    });
  }
}

async function registerForPush(apiBase: string): Promise<string> {
  if (!Device.isDevice) {
    return "模拟器无法注册推送";
  }
  const granted = await ensureNotifyPermission();
  if (!granted) {
    return "未授予通知权限";
  }

  const projectId =
    Constants.easConfig?.projectId ??
    Constants.expoConfig?.extra?.eas?.projectId;
  const tokenResp = await Notifications.getExpoPushTokenAsync(
    projectId ? { projectId } : undefined
  );
  const token = tokenResp.data;
  const resp = await fetch(`${apiBase.replace(/\/$/, "")}/api/devices/register`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token, platform: Platform.OS }),
  });
  if (!resp.ok) {
    throw new Error(`注册推送失败 HTTP ${resp.status}`);
  }
  return `已注册推送 ${token.slice(0, 18)}…`;
}

function moneyText(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return `${value > 0 ? "+" : ""}${value.toFixed(2)}`;
}

function isoLocal(d: Date): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T` +
    `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

/**
 * bar_time 的口径按周期不同：1m/5m 存段首，30m/1h/2h 是会话合成、存的就是段尾，
 * 1d 存交易日（偶有 16:00 的 UTC 写法）。卡片统一显示这根的收盘时刻。
 */
function barCloseText(barTime: string, durationSec?: number): string {
  const dur = durationSec ?? 0;
  if (!dur) return barTime;
  if (dur >= 1800 && dur < 86400) return barTime;
  const d = new Date(barTime);
  if (Number.isNaN(d.getTime())) return barTime;
  if (dur >= 86400) {
    if (d.getHours() >= 16) d.setDate(d.getDate() + 1);
    d.setHours(15, 0, 0, 0);
  } else {
    d.setSeconds(d.getSeconds() + dur);
  }
  return isoLocal(d);
}

function App() {
  const [tab, setTab] = useState<AlertMode | "board" | "brief" | "hits" | "settings">("alerts");
  const [apiBase, setApiBase] = useState(DEFAULT_API);
  const [apiInput, setApiInput] = useState(DEFAULT_API);
  const [alerts, setAlerts] = useState<AlertItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [pushStatus, setPushStatus] = useState("推送未注册");
  const [boardDay, setBoardDay] = useState("");
  const [board, setBoard] = useState<BoardData | null>(null);
  const [boardError, setBoardError] = useState("");
  const [boardLoading, setBoardLoading] = useState(false);
  const [brief, setBrief] = useState<BriefData | null>(null);
  const [briefText, setBriefText] = useState("");
  const [briefLoading, setBriefLoading] = useState(false);
  const [briefSaving, setBriefSaving] = useState(false);
  const [briefError, setBriefError] = useState("");
  const [tf, setTf] = useState("");
  const [alertMode, setAlertMode] = useState<AlertMode>("alerts");
  const [search, setSearch] = useState("");
  const knownIds = useRef<Set<string>>(new Set());
  const seeded = useRef(false);
  const tfRef = useRef("");
  const modeRef = useRef<AlertMode>("alerts");
  const appState = useRef(AppState.currentState);

  const base = useMemo(() => apiBase.replace(/\/$/, ""), [apiBase]);

  // 本地按品种过滤已拉到的告警：名称、代码（KQ.m@DCE.eb）、kind、reason 都能命中
  const shownAlerts = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return alerts;
    return alerts.filter((item) =>
      [item.symbol, item.kind, item.extra?.name, item.extra?.code, item.reason]
        .filter(Boolean)
        .join(" ")
        .toLowerCase()
        .includes(q),
    );
  }, [alerts, search]);

  const loadSettings = useCallback(async () => {
    const saved = await AsyncStorage.getItem(STORAGE_API);
    if (saved) {
      setApiBase(saved);
      setApiInput(saved);
    } else {
      setTab("settings");
    }
  }, []);

  const saveApi = useCallback(async () => {
    const next = apiInput.trim().replace(/\/$/, "") || DEFAULT_API;
    await AsyncStorage.setItem(STORAGE_API, next);
    setApiBase(next);
  }, [apiInput]);

  const fetchAlerts = useCallback(async () => {
    try {
      const dur = tfRef.current;
      const query =
        (dur ? `&duration=${encodeURIComponent(dur)}` : "") + MODE_QUERY[modeRef.current];
      const resp = await fetch(`${base}/api/alerts?limit=200${query}`);
      if (!resp.ok) {
        throw new Error(`HTTP ${resp.status}`);
      }
      const data = await resp.json();
      const items: AlertItem[] = data.alerts ?? [];
      const fresh = items.filter((item) => !knownIds.current.has(item.id));
      for (const item of items) {
        knownIds.current.add(item.id);
      }
      if (seeded.current && fresh.length > 0) {
        const allowed = await ensureNotifyPermission();
        if (allowed) {
          await showLocalAlerts(fresh);
        }
      } else {
        seeded.current = true;
      }
      setAlerts(items);
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [base]);

  const fetchBoard = useCallback(async (day?: string) => {
    setBoardLoading(true);
    try {
      const query = day ? `?date=${encodeURIComponent(day)}` : "";
      const resp = await fetch(`${base}/api/paper/board${query}`);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data: BoardData = await resp.json();
      setBoard(data);
      setBoardDay(data.date);
      setBoardError("");
    } catch (e) {
      setBoardError(e instanceof Error ? e.message : String(e));
    } finally {
      setBoardLoading(false);
    }
  }, [base]);

  const fetchBrief = useCallback(async () => {
    setBriefLoading(true);
    try {
      const resp = await fetch(`${base}/api/daily-brief`);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data: BriefData = await resp.json();
      setBrief(data);
      setBriefText(data.text || "");
      setBriefError("");
    } catch (e) {
      setBriefError(e instanceof Error ? e.message : String(e));
    } finally {
      setBriefLoading(false);
    }
  }, [base]);

  const saveBrief = useCallback(async () => {
    setBriefSaving(true);
    try {
      const resp = await fetch(`${base}/api/daily-brief`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: briefText }),
      });
      const body = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        throw new Error(typeof body.detail === "string" ? body.detail : `HTTP ${resp.status}`);
      }
      setBrief(body as BriefData);
      setBriefText((body as BriefData).text || briefText);
      setBriefError("");
      Alert.alert("已保存", (body as BriefData).message || "汇总已解析");
    } catch (e) {
      setBriefError(e instanceof Error ? e.message : String(e));
    } finally {
      setBriefSaving(false);
    }
  }, [base, briefText]);

  const setupPush = useCallback(async () => {
    try {
      const msg = await registerForPush(base);
      setPushStatus(msg);
    } catch (e) {
      // FCM/Firebase 未配置时 Expo 会抛英文长错误；此时只有 App 没被杀掉、轮询还在跑才有通知
      const raw = e instanceof Error ? e.message : String(e);
      const isFcm =
        /FirebaseApp|fcm-credentials|getExpoPushTokenAsync|Default FirebaseApp/i.test(
          raw
        );
      setPushStatus(
        isFcm ? "通知仅在 App 存活时推送，彻底关闭 App 后收不到" : raw
      );
    }
  }, [base]);

  const openAlertTab = (mode: AlertMode) => {
    modeRef.current = mode;
    setAlertMode(mode);
    setTab(mode);
    setLoading(true);
    fetchAlerts();
  };

  const refreshCurrent = () => {
    if (tab === "board") {
      fetchBoard(boardDay || undefined);
    } else if (tab === "brief" || tab === "hits") {
      fetchBrief();
    } else {
      setLoading(true);
      fetchAlerts();
    }
  };

  useEffect(() => {
    loadSettings();
  }, [loadSettings]);

  useEffect(() => {
    knownIds.current = new Set();
    seeded.current = false;
    setLoading(true);
    fetchAlerts();
    setupPush();
    const timer = setInterval(() => {
      fetchAlerts();
      // 对照页也跟着刷，14:45 后新命中能看见
      if (tab === "hits" || tab === "brief") {
        fetchBrief();
      }
    }, 15000);
    const sub = AppState.addEventListener("change", (next) => {
      if (appState.current.match(/inactive|background/) && next === "active") {
        fetchAlerts();
        if (tab === "hits" || tab === "brief") fetchBrief();
      }
      appState.current = next;
    });
    return () => {
      clearInterval(timer);
      sub.remove();
    };
  }, [fetchAlerts, fetchBrief, setupPush, tab]);

  return (
    <SafeAreaView style={styles.root}>
      <StatusBar barStyle="light-content" />
      <View style={styles.header}>
        <Text style={styles.brand}>期货形态告警</Text>
        <Text style={styles.sub}>头肩 / 三重形态 · 实时通知</Text>
        <View style={styles.tabs}>
          <Pressable style={[styles.tab, tab === "alerts" ? styles.tabOn : null]} onPress={() => openAlertTab("alerts")}>
            <Text style={styles.tabText}>告警</Text>
          </Pressable>
          <Pressable style={[styles.tab, tab === "prov" ? styles.tabOn : null]} onPress={() => openAlertTab("prov")}>
            <Text style={styles.tabText}>抢跑</Text>
          </Pressable>
          <Pressable style={[styles.tab, tab === "strict" ? styles.tabOn : null]} onPress={() => openAlertTab("strict")}>
            <Text style={styles.tabText}>严格</Text>
          </Pressable>
          <Pressable style={[styles.tab, tab === "super" ? styles.tabOn : null]} onPress={() => openAlertTab("super")}>
            <Text style={styles.tabText}>超严格</Text>
          </Pressable>
          <Pressable style={[styles.tab, tab === "conf" ? styles.tabOn : null]} onPress={() => openAlertTab("conf")}>
            <Text style={styles.tabText}>冲突</Text>
          </Pressable>
          <Pressable
            style={[styles.tab, tab === "board" ? styles.tabOn : null]}
            onPress={() => {
              setTab("board");
              fetchBoard(boardDay || undefined);
            }}
          >
            <Text style={styles.tabText}>看板</Text>
          </Pressable>
          <Pressable
            style={[styles.tab, tab === "brief" ? styles.tabOn : null]}
            onPress={() => {
              setTab("brief");
              fetchBrief();
            }}
          >
            <Text style={styles.tabText}>汇总</Text>
          </Pressable>
          <Pressable
            style={[styles.tab, tab === "hits" ? styles.tabOn : null]}
            onPress={() => {
              setTab("hits");
              fetchBrief();
            }}
          >
            <Text style={styles.tabText}>对照</Text>
          </Pressable>
          <Pressable
            style={[styles.tab, tab === "settings" ? styles.tabOn : null]}
            onPress={() => setTab("settings")}
          >
            <Text style={styles.tabText}>设置</Text>
          </Pressable>
          {tab === "settings" ? null : (
            <Pressable style={[styles.tab, styles.chipGhost]} onPress={refreshCurrent}>
              <Text style={styles.tabText}>刷新</Text>
            </Pressable>
          )}
        </View>
      </View>

      {tab === "settings" ? (
        <View style={styles.card}>
          <Text style={styles.label}>服务器地址（电脑局域网 IP）</Text>
          <TextInput
            style={styles.input}
            value={apiInput}
            onChangeText={setApiInput}
            autoCapitalize="none"
            autoCorrect={false}
            placeholder="http://192.168.x.x:8000"
            placeholderTextColor="#7A8B9A"
          />
          <View style={styles.row}>
            <Pressable style={styles.btn} onPress={saveApi}>
              <Text style={styles.btnText}>保存并连接</Text>
            </Pressable>
          </View>
          <Text style={styles.meta}>打开后每 15 秒刷新列表。K线时间≠发现时间。</Text>
          {pushStatus ? <Text style={styles.meta}>{pushStatus}</Text> : null}
          {error ? <Text style={styles.error}>连接失败：{error}</Text> : null}
        </View>
      ) : tab === "board" ? (
        <BoardPane
          board={board}
          loading={boardLoading}
          error={boardError}
          base={base}
          onSelect={(day) => fetchBoard(day)}
          onClosed={() => fetchBoard(boardDay || undefined)}
        />
      ) : tab === "brief" ? (
        <BriefEditPane
          brief={brief}
          text={briefText}
          loading={briefLoading}
          saving={briefSaving}
          error={briefError}
          onChangeText={setBriefText}
          onSave={saveBrief}
          onRefresh={fetchBrief}
        />
      ) : tab === "hits" ? (
        <BriefHitsPane
          brief={brief}
          loading={briefLoading}
          error={briefError}
          onRefresh={fetchBrief}
        />
      ) : (
        <>
          {error ? (
            <Text style={styles.connWarn}>连不上服务器，请到「设置」检查服务器地址</Text>
          ) : null}
          <View style={styles.searchRow}>
            <TextInput
              style={styles.search}
              value={search}
              onChangeText={setSearch}
              placeholder="搜品种：名称或代码，如 苯乙烯 / eb"
              placeholderTextColor="#7A8B9A"
              autoCapitalize="none"
              autoCorrect={false}
              returnKeyType="search"
            />
            {search ? (
              <Pressable style={styles.searchClear} onPress={() => setSearch("")}>
                <Text style={styles.searchClearText}>清除</Text>
              </Pressable>
            ) : null}
          </View>
          <View style={styles.tfRow}>
            {TF_CHIPS.map((label) => (
              <Pressable
                key={label || "all"}
                style={[styles.tab, tf === label ? styles.tabOn : null]}
                onPress={() => {
                  tfRef.current = label;
                  setTf(label);
                  setLoading(true);
                  fetchAlerts();
                }}
              >
                <Text style={styles.tabText}>{label || "全部"}</Text>
              </Pressable>
            ))}
          </View>
          {loading ? (
            <ActivityIndicator color="#E8B86D" style={{ marginTop: 24 }} />
          ) : (
            <FlatList
              data={shownAlerts}
              keyExtractor={(item) => item.id}
              contentContainerStyle={styles.list}
              keyboardShouldPersistTaps="handled"
              ListHeaderComponent={
                alertMode === "prov" ? (
                  <Text style={styles.meta}>
                    抢跑＝收盘前 15 分钟拿还没收线的 30m/1h/2h 半截 K 提前预警，只提醒不开仓；到收线形态仍可能走样。
                  </Text>
                ) : alertMode === "strict" ? (
                  <Text style={styles.meta}>
                    严格＝同一根上多道闸（肩差、形态根数、头比肩/三重量能）的高优先级头肩；同形态的常规告警不重复列出；模拟盘只从严格/超严格开仓。
                  </Text>
                ) : alertMode === "super" ? (
                  <Text style={styles.meta}>
                    超严格＝严格档再套六条（颈线方向、右肩离颈≤40%头深、肩差等）；只告警+飞书；和严格同形态时严格先占开仓坑。
                  </Text>
                ) : alertMode === "conf" ? (
                  <Text style={styles.meta}>
                    冲突＝小周期形态压在大周期反向形态里。降权＝大形态还没破颈线，仍会开仓；禁止开仓＝大形态已确认突破，模拟盘那笔已拦下，另发一条超严重告警并推飞书。
                  </Text>
                ) : null
              }
              ListEmptyComponent={
                <Text style={styles.empty}>
                  {search.trim()
                    ? `没有匹配「${search.trim()}」的告警。`
                    : alertMode === "prov"
                      ? "暂无抢跑提醒。日盘 14:45–15:00、夜盘 22:30–23:00 才会产生。"
                      : alertMode === "strict"
                        ? "暂无严格告警。要同时过肩差、形态根数、三重量能等闸才会出。"
                        : alertMode === "super"
                          ? "暂无超严格告警。要过严格档 + 六条附加校验才会出。"
                          : alertMode === "conf"
                            ? "暂无周期冲突。要小周期反向形态正好落在大周期形态区间内才会出。"
                            : tf
                              ? `「${tf}」周期暂无告警。`
                              : "暂无告警。新形态出现后会推到这里和通知栏。"}
                </Text>
              }
              renderItem={({ item }) => <AlertCard item={item} base={base} />}
            />
          )}
        </>
      )}
    </SafeAreaView>
  );
}

// 周期冲突文案：block 是模拟盘已被拦下，downgrade 只是大周期压着、仍会开仓
function conflictText(cf: TfConflict): string {
  const act =
    cf.action === "block"
      ? "周期冲突 · 禁止开仓"
      : cf.action === "downgrade"
        ? "周期冲突 · 降权观察"
        : `周期冲突 · ${cf.action ?? ""}`;
  const w = typeof cf.weight === "number" ? ` 权重 ${cf.weight.toFixed(2)}` : "";
  const larges = (cf.large ?? [])
    .map(
      (l) =>
        `${TF_TEXT[l.duration_sec ?? 0] ?? String(l.duration_sec ?? "")}${
          l.pattern === "head_shoulder_bottom" ? "头肩底" : "头肩顶"
        }·${l.status === "confirmed" ? "已确认" : "候选"}`
    )
    .join(" / ");
  return larges ? `${act}${w} · 大周期：${larges}` : `${act}${w}`;
}

function AlertCard({ item, base }: { item: AlertItem; base: string }) {
  const [open, setOpen] = useState(false);
  const [detail, setDetail] = useState<ExecutionDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [manual, setManual] = useState<{ ok: boolean; text: string } | null>(null);
  // 右肩价就是告警当根已收盘 K 线的收盘价，拿来当手动价位的初值
  const [price, setPrice] = useState(() => {
    const right = item.extra?.detail?.right;
    return right === undefined || right === null ? "" : String(right);
  });
  const [lots, setLots] = useState("1");

  const loadDetail = async () => {
    setLoading(true);
    setError("");
    try {
      const resp = await fetch(`${base}/api/alerts/${encodeURIComponent(item.id)}/execution`);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      setDetail((await resp.json()) as ExecutionDetail);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  };

  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (next && !detail && !loading) void loadDetail();
  };

  const send = async (side: "long" | "short", lotsNum: number) => {
    setBusy(true);
    setManual(null);
    try {
      const resp = await fetch(`${base}/api/paper/open`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          alert_id: item.id,
          side,
          price: Number(price.trim()),
          lots: lotsNum,
        }),
      });
      const body = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        throw new Error(typeof body.detail === "string" ? body.detail : `HTTP ${resp.status}`);
      }
      setManual({
        ok: true,
        text: `已开${body.side_text} ${body.lots} 手 @ ${body.open_price}　止盈 ${body.tp_price}　止损 ${body.sl_price}　保证金 ${Number(body.margin).toFixed(0)}`,
      });
      void loadDetail();
    } catch (e) {
      setManual({ ok: false, text: e instanceof Error ? e.message : String(e) });
    } finally {
      setBusy(false);
    }
  };

  const askOpen = (side: "long" | "short") => {
    const value = Number(price.trim());
    if (!(value > 0)) {
      setManual({ ok: false, text: "价位要填一个大于 0 的数字" });
      return;
    }
    const n = Number(lots.trim());
    if (!Number.isInteger(n) || n < 1 || n > MAX_MANUAL_LOTS) {
      setManual({ ok: false, text: `手数只能是 1 到 ${MAX_MANUAL_LOTS} 的整数` });
      return;
    }
    setLots(String(n));
    Alert.alert(
      side === "long" ? "买入开多" : "卖出开空",
      `模拟盘按 ${value} 开 ${n} 手，止盈止损仍用这条形态高度的 0.8 和 0.2。`,
      [
        { text: "取消", style: "cancel" },
        { text: "确认开仓", onPress: () => void send(side, n) },
      ]
    );
  };

  const code = item.extra?.code || item.symbol;
  const name = item.extra?.name || productNameFromSymbol(code);
  const duration = item.extra?.duration ? ` · ${item.extra.duration}` : "";
  const trade = detail?.trade;
  return (
    <View style={[styles.alert, item.read ? null : styles.alertNew]}>
      {/* 输入框和按钮不能压在整卡 Pressable 里，否则点一下就把卡片收起来了 */}
      <Pressable onPress={toggle}>
        <Text style={styles.alertTitle}>
          {name}
          {duration} · {item.kind}
        </Text>
        <Text style={styles.alertCode}>{code}</Text>
        <Text style={styles.alertTime}>
          K线收盘 {barCloseText(item.bar_time, item.extra?.duration_sec)}
        </Text>
        <Text style={styles.alertTime}>发现时间 {item.created_at}</Text>
        <Text style={styles.alertReason}>{item.reason}</Text>
        {item.extra?.tf_conflict ? (
          <Text
            style={
              item.extra.tf_conflict.action === "block"
                ? styles.conflictBlock
                : styles.conflictWarn
            }
          >
            {conflictText(item.extra.tf_conflict)}
          </Text>
        ) : null}
        {item.extra?.daily_brief ? (
          <Text style={styles.briefHitBadge}>
            {item.extra.daily_brief_priority ? "每日对照·重点" : "每日对照"}
            {item.extra.daily_brief_note ? ` · ${item.extra.daily_brief_note}` : ""}
          </Text>
        ) : null}
        <Text style={styles.detailHint}>{open ? "收起执行详情 ▲" : "查看执行详情 ▼"}</Text>
      </Pressable>
      {open ? (
        <Image
          source={{ uri: `${base}/api/alerts/${encodeURIComponent(item.id)}/chart.png` }}
          style={styles.chartImg}
          resizeMode="contain"
        />
      ) : null}
      {open ? (
        loading ? (
          <ActivityIndicator color="#E8B86D" style={{ marginTop: 8 }} />
        ) : error ? (
          <Text style={styles.error}>执行详情加载失败：{error}</Text>
        ) : detail ? (
          <View style={styles.detailBox}>
            <Text style={styles.detailNote}>{detail.note}</Text>
            {trade ? (
              <>
                <Text style={styles.detailLine}>
                  {trade.open_time_bj} {trade.side_text} {trade.open_price} × {trade.lots} 手　保证金 {Number(trade.margin).toFixed(0)}
                </Text>
                <Text style={styles.detailLine}>
                  止盈 {trade.tp_price}　止损 {trade.sl_price}　开仓手续费 {Number(trade.fee_open).toFixed(2)}
                </Text>
                {trade.status === "open" ? (
                  <>
                    <Text style={styles.detailLine}>现价 {trade.last_price ?? "—"}</Text>
                    <Text style={[styles.detailLine, { color: pnlColor(trade.unrealized) }]}>
                      浮动盈亏 {moneyText(trade.unrealized)}
                    </Text>
                  </>
                ) : (
                  <>
                    <Text style={styles.detailLine}>
                      平仓 {trade.close_time_bj || "—"}　{trade.close_price ?? "—"}　{trade.close_reason || ""}
                    </Text>
                    <Text style={[styles.detailLine, { color: pnlColor(trade.net_pnl) }]}>
                      净盈亏 {moneyText(trade.net_pnl)}
                    </Text>
                  </>
                )}
              </>
            ) : null}
          </View>
        ) : null
      ) : null}
      {open && !item.extra?.provisional ? (
        <View style={styles.manualBox}>
          <Text style={styles.manualLabel}>手动开仓（模拟盘）</Text>
          <View style={styles.manualRow}>
            <TextInput
              style={styles.manualInput}
              value={price}
              onChangeText={setPrice}
              keyboardType="decimal-pad"
              placeholder="价位"
              placeholderTextColor="#7A8B9A"
            />
            <TextInput
              style={styles.lotsInput}
              value={lots}
              onChangeText={setLots}
              keyboardType="number-pad"
              maxLength={2}
              placeholder="手数"
              placeholderTextColor="#7A8B9A"
            />
          </View>
          <View style={styles.manualBtnRow}>
            <Pressable style={styles.buyBtn} onPress={() => askOpen("long")} disabled={busy}>
              <Text style={styles.manualBtnText}>买入</Text>
            </Pressable>
            <Pressable style={styles.sellBtn} onPress={() => askOpen("short")} disabled={busy}>
              <Text style={styles.manualBtnText}>卖出</Text>
            </Pressable>
          </View>
          {busy ? (
            <ActivityIndicator color="#E8B86D" style={{ marginTop: 8 }} />
          ) : manual ? (
            <Text style={manual.ok ? styles.manualOk : styles.manualBad}>{manual.text}</Text>
          ) : null}
          <Text style={styles.manualHint}>
            手数 1~{MAX_MANUAL_LOTS}，保证金与手续费按手数一起扣；价位偏离最新入库价 5%
            以上按填错拒单，可用资金不够、该品种该周期已有持仓也会拒。
          </Text>
        </View>
      ) : null}
    </View>
  );
}

function pnlColor(value: number | null | undefined): string {
  if (value === null || value === undefined || value === 0) return "#F4F0E8";
  return value > 0 ? "#FF6B6B" : "#3DDC97";
}

function BriefEditPane({
  brief,
  text,
  loading,
  saving,
  error,
  onChangeText,
  onSave,
  onRefresh,
}: {
  brief: BriefData | null;
  text: string;
  loading: boolean;
  saving: boolean;
  error: string;
  onChangeText: (v: string) => void;
  onSave: () => void;
  onRefresh: () => void;
}) {
  const items = brief?.items ?? [];
  return (
    <ScrollView contentContainerStyle={styles.list} keyboardShouldPersistTaps="handled">
      <Text style={styles.meta}>
        按行写今天看法，例如「菜粕看跌，头肩顶」「PVC，PTA看跌，头肩顶形成中」「燃油看涨，2小时头肩底，重点」。
        {brief?.match_after ? ` ${brief.match_after} 后与系统告警对照。` : " 14:45 后与系统告警对照。"}
      </Text>
      <TextInput
        style={styles.briefInput}
        value={text}
        onChangeText={onChangeText}
        multiline
        textAlignVertical="top"
        placeholder={"菜粕看跌，头肩顶\n棉花看跌，头肩顶，重点\n硅铁看涨，日线头肩底"}
        placeholderTextColor="#7A8B9A"
        autoCorrect={false}
      />
      <View style={styles.row}>
        <Pressable style={[styles.btn, saving ? { opacity: 0.6 } : null]} onPress={onSave} disabled={saving}>
          <Text style={styles.btnText}>{saving ? "保存中…" : "保存汇总"}</Text>
        </Pressable>
        <Pressable style={[styles.btn, styles.chipGhost]} onPress={onRefresh}>
          <Text style={styles.btnText}>重新加载</Text>
        </Pressable>
      </View>
      {loading ? <ActivityIndicator color="#E8B86D" style={{ marginTop: 12 }} /> : null}
      {error ? <Text style={styles.error}>汇总失败：{error}</Text> : null}
      {brief?.message ? <Text style={styles.meta}>{brief.message}</Text> : null}
      {brief?.updated_at ? <Text style={styles.meta}>上次保存 {brief.updated_at}</Text> : null}
      <Text style={[styles.label, { marginTop: 16 }]}>识别结果（{items.length}）</Text>
      {items.length === 0 && !loading ? (
        <Text style={styles.empty}>还没有可识别的条目。</Text>
      ) : null}
      {items.map((it, idx) => (
        <View key={`${it.raw}-${idx}`} style={[styles.alert, it.ok === false ? styles.briefBad : null]}>
          <Text style={styles.alertTitle}>
            {(it.names || []).join("、") || "未识别品种"}
            {it.direction_text ? ` · ${it.direction_text}` : ""}
            {it.pattern_text ? ` · ${it.pattern_text}` : ""}
            {it.duration ? ` · ${it.duration}` : ""}
            {it.priority ? " · 重点" : ""}
            {it.forming ? " · 形成中" : ""}
          </Text>
          <Text style={styles.alertCode}>{(it.product_codes || []).join(", ")}</Text>
          <Text style={styles.alertReason}>{it.note || it.raw}</Text>
          {it.error ? <Text style={styles.error}>{it.error}</Text> : null}
        </View>
      ))}
    </ScrollView>
  );
}

function BriefHitsPane({
  brief,
  loading,
  error,
  onRefresh,
}: {
  brief: BriefData | null;
  loading: boolean;
  error: string;
  onRefresh: () => void;
}) {
  const matches = brief?.matches ?? [];
  return (
    <ScrollView contentContainerStyle={styles.list}>
      <View style={styles.row}>
        <Text style={[styles.meta, { flex: 1, marginTop: 0 }]}>
          {brief?.window_open
            ? `对照窗口已开（${brief.match_after || "14:45"} 后）· ${brief.message || ""}`
            : `未到对照时间（${brief?.match_after || "14:45"} 后才匹配）。可先写「汇总」。`}
        </Text>
        <Pressable style={[styles.btn, styles.chipGhost]} onPress={onRefresh}>
          <Text style={styles.btnText}>刷新</Text>
        </Pressable>
      </View>
      {loading ? <ActivityIndicator color="#E8B86D" style={{ marginTop: 12 }} /> : null}
      {error ? <Text style={styles.error}>对照失败：{error}</Text> : null}
      {matches.length === 0 && !loading ? (
        <Text style={styles.empty}>
          {brief?.window_open
            ? "暂无与汇总一致的告警，尾盘可继续刷新。"
            : "到点后命中会列在这里，并标记到对应告警上。"}
        </Text>
      ) : null}
      {matches.map((m) => (
        <View
          key={m.alert_id}
          style={[styles.alert, m.priority ? styles.briefPriority : styles.briefHit]}
        >
          <Text style={styles.alertTitle}>
            {m.name}
            {m.duration ? ` · ${m.duration}` : ""} · {m.kind}
            {m.priority ? " · 重点" : ""}
          </Text>
          <Text style={styles.alertCode}>{m.symbol}</Text>
          <Text style={styles.alertTime}>
            汇总：{m.brief_note || `${m.direction_text || ""} ${m.pattern_text || ""}`}
          </Text>
          <Text style={styles.alertTime}>K线 {m.bar_time || "—"}　命中 {m.matched_at || "—"}</Text>
          {m.reason ? <Text style={styles.alertReason}>{m.reason}</Text> : null}
        </View>
      ))}
    </ScrollView>
  );
}

function BoardPane({
  board,
  loading,
  error,
  base,
  onSelect,
  onClosed,
}: {
  board: BoardData | null;
  loading: boolean;
  error: string;
  base: string;
  onSelect: (day: string) => void;
  onClosed: () => void;
}) {
  const summary = board?.summary;
  const closeTrade = (item: BoardTrade) => {
    Alert.alert("手动平仓", `确认按最新价平掉 ${item.name} · ${item.duration}？`, [
      { text: "取消", style: "cancel" },
      {
        text: "平仓",
        style: "destructive",
        onPress: async () => {
          try {
            const resp = await fetch(`${base}/api/paper/close?trade_id=${item.id}`, {
              method: "POST",
            });
            const body = await resp.json().catch(() => ({}));
            if (!resp.ok) {
              throw new Error(typeof body.detail === "string" ? body.detail : `HTTP ${resp.status}`);
            }
            onClosed();
          } catch (e) {
            Alert.alert("平仓失败", e instanceof Error ? e.message : String(e));
          }
        },
      },
    ]);
  };
  return (
    <ScrollView contentContainerStyle={styles.list}>
      <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.dayRow}>
        {(board?.days ?? []).map((day) => (
          <Pressable
            key={day}
            style={[styles.dayChip, day === board?.date ? styles.dayChipOn : null]}
            onPress={() => onSelect(day)}
          >
            <Text style={styles.dayText}>{day === board?.today ? `今天 ${day.slice(5)}` : day}</Text>
          </Pressable>
        ))}
      </ScrollView>
      {loading ? <ActivityIndicator color="#E8B86D" /> : null}
      {error ? <Text style={styles.error}>看板加载失败：{error}</Text> : null}
      {summary ? (
        <View style={styles.statGrid}>
          <Stat label="平仓净盈亏" value={moneyText(summary.net_pnl)} pnl={summary.net_pnl} />
          <Stat label={summary.is_today ? "当前本金" : "当日最后本金"} value={summary.equity === null ? "—" : summary.equity.toFixed(2)} />
          <Stat label="开仓 / 平仓" value={`${summary.opened} / ${summary.closed}`} />
          <Stat label="胜率" value={summary.win_rate === null ? "—" : `${Math.round(summary.win_rate * 100)}%`} />
          <Stat label="手续费" value={summary.fee.toFixed(2)} />
          <Stat label="持仓浮动" value={moneyText(summary.unrealized)} pnl={summary.unrealized} />
        </View>
      ) : null}
      {(board?.trades ?? []).length === 0 && !loading ? (
        <Text style={styles.empty}>这一天没有开仓、平仓或持仓。</Text>
      ) : null}
      {(board?.trades ?? []).map((item) => {
        const open = !!item.can_close;
        return (
          <View key={item.id} style={styles.alert}>
            <Text style={styles.alertTitle}>
              {item.name} · {item.duration} · {item.side_text} · {item.mark}
            </Text>
            <Text style={styles.alertCode}>{item.symbol}</Text>
            <Text style={styles.alertTime}>
              开仓 {item.open_time}　{item.open_price} × {item.lots} 手
            </Text>
            <Text style={styles.alertTime}>
              平仓 {item.close_time || "—"}　{item.close_reason || ""}
            </Text>
            {open && item.last_price != null ? (
              <Text style={styles.alertTime}>现价 {item.last_price}</Text>
            ) : null}
            <Text style={styles.alertReason}>
              手续费 {Number(item.fee_open || 0).toFixed(2)}　
              {open ? "浮动 " : "净盈亏 "}
              <Text style={{ color: pnlColor(open ? item.unrealized : item.net_pnl) }}>
                {moneyText(open ? item.unrealized ?? null : item.net_pnl)}
              </Text>
            </Text>
            {open ? (
              <Pressable style={styles.closeBtn} onPress={() => closeTrade(item)}>
                <Text style={styles.closeBtnText}>平仓</Text>
              </Pressable>
            ) : null}
          </View>
        );
      })}
    </ScrollView>
  );
}

function Stat({ label, value, pnl }: { label: string; value: string; pnl?: number | null }) {
  const color = pnl === null || pnl === undefined || pnl === 0 ? "#F4F0E8" : pnl > 0 ? "#FF6B6B" : "#3DDC97";
  return (
    <View style={styles.stat}>
      <Text style={styles.meta}>{label}</Text>
      <Text style={[styles.statValue, { color }]}>{value}</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: "#0B1F33" },
  header: { paddingHorizontal: 20, paddingTop: 12, paddingBottom: 8 },
  brand: {
    color: "#F4F0E8",
    fontSize: 28,
    fontWeight: "700",
    letterSpacing: 1,
  },
  sub: { color: "#9BB0C1", marginTop: 4, fontSize: 14 },
  tabs: { flexDirection: "row", flexWrap: "wrap", gap: 8, marginTop: 12 },
  tfRow: { flexDirection: "row", flexWrap: "wrap", alignItems: "flex-start", gap: 8, paddingHorizontal: 16, paddingBottom: 12, paddingTop: 4 },
  searchRow: { flexDirection: "row", alignItems: "center", gap: 8, paddingHorizontal: 16, paddingTop: 4, paddingBottom: 8 },
  search: {
    flex: 1,
    backgroundColor: "#0B1F33",
    color: "#F4F0E8",
    borderRadius: 8,
    paddingHorizontal: 12,
    paddingVertical: 8,
    borderWidth: 1,
    borderColor: "#2A4A66",
    fontSize: 14,
  },
  searchClear: { backgroundColor: "#143049", borderRadius: 8, paddingHorizontal: 12, paddingVertical: 9 },
  searchClearText: { color: "#C7D3DE", fontSize: 13 },
  tab: { paddingHorizontal: 14, paddingVertical: 8, borderRadius: 999, backgroundColor: "#143049", alignSelf: "flex-start" },
  tabOn: { backgroundColor: "#C45C26" },
  tabText: { color: "#F4F0E8", fontWeight: "700" },
  dayRow: { gap: 8, paddingBottom: 12 },
  dayChip: { backgroundColor: "#143049", borderRadius: 999, paddingHorizontal: 12, paddingVertical: 8 },
  dayChipOn: { backgroundColor: "#C45C26" },
  dayText: { color: "#F4F0E8", fontSize: 13 },
  statGrid: { flexDirection: "row", flexWrap: "wrap", gap: 8, marginBottom: 12 },
  stat: { width: "48%", backgroundColor: "#143049", borderRadius: 12, padding: 12 },
  statValue: { marginTop: 6, fontSize: 18, fontWeight: "700" },
  card: {
    marginHorizontal: 16,
    marginBottom: 8,
    padding: 14,
    borderRadius: 12,
    backgroundColor: "#143049",
  },
  label: { color: "#C7D3DE", marginBottom: 8, fontSize: 13 },
  input: {
    backgroundColor: "#0B1F33",
    color: "#F4F0E8",
    borderRadius: 8,
    paddingHorizontal: 12,
    paddingVertical: 10,
    borderWidth: 1,
    borderColor: "#2A4A66",
  },
  row: { flexDirection: "row", gap: 10, marginTop: 10 },
  btn: {
    backgroundColor: "#C45C26",
    paddingHorizontal: 14,
    paddingVertical: 10,
    borderRadius: 8,
  },
  chipGhost: { backgroundColor: "#2A4A66" },
  btnText: { color: "#FFF", fontWeight: "600" },
  meta: { color: "#8FA3B5", marginTop: 10, fontSize: 12 },
  error: { color: "#FF8F8F", marginTop: 6, fontSize: 12 },
  connWarn: { color: "#FF8F8F", paddingHorizontal: 16, paddingTop: 4, fontSize: 12 },
  list: { padding: 16, paddingBottom: 40 },
  empty: { color: "#8FA3B5", textAlign: "center", marginTop: 40 },
  alert: {
    backgroundColor: "#143049",
    borderRadius: 12,
    padding: 14,
    marginBottom: 10,
    borderLeftWidth: 3,
    borderLeftColor: "#2A4A66",
  },
  alertNew: { borderLeftColor: "#E8B86D" },
  alertTitle: { color: "#F4F0E8", fontSize: 16, fontWeight: "700" },
  alertCode: { color: "#7A8B9A", marginTop: 2, fontSize: 11 },
  alertTime: { color: "#9BB0C1", marginTop: 4, fontSize: 12 },
  alertReason: { color: "#D7E0E8", marginTop: 8, lineHeight: 20 },
  conflictBlock: { color: "#FF8A8A", backgroundColor: "#3A1420", borderWidth: 1, borderColor: "#7A2B3A", borderRadius: 6, paddingHorizontal: 8, paddingVertical: 5, marginTop: 8, fontSize: 12, fontWeight: "700" },
  conflictWarn: { color: "#E8B86D", backgroundColor: "#33291A", borderWidth: 1, borderColor: "#6B5327", borderRadius: 6, paddingHorizontal: 8, paddingVertical: 5, marginTop: 8, fontSize: 12 },
  briefHitBadge: {
    color: "#0B1F33",
    backgroundColor: "#E8B86D",
    borderRadius: 6,
    paddingHorizontal: 8,
    paddingVertical: 5,
    marginTop: 8,
    fontSize: 12,
    fontWeight: "700",
    overflow: "hidden",
  },
  briefInput: {
    minHeight: 180,
    backgroundColor: "#0B1F33",
    color: "#F4F0E8",
    borderRadius: 8,
    paddingHorizontal: 12,
    paddingVertical: 10,
    borderWidth: 1,
    borderColor: "#2A4A66",
    fontSize: 15,
    lineHeight: 22,
    marginTop: 8,
  },
  briefHit: { borderLeftColor: "#E8B86D" },
  briefPriority: { borderLeftColor: "#C45C26" },
  briefBad: { borderLeftColor: "#FF8F8F" },
  detailHint: { color: "#E8B86D", marginTop: 8, fontSize: 12, fontWeight: "600" },
  chartImg: {
    width: "100%",
    height: 220,
    marginTop: 8,
    borderRadius: 8,
    backgroundColor: "#0E1A24",
  },
  detailBox: {
    marginTop: 8,
    paddingTop: 8,
    borderTopWidth: 1,
    borderTopColor: "#2A4A66",
  },
  detailNote: { color: "#9BB0C1", fontSize: 12, marginBottom: 4 },
  detailLine: { color: "#D7E0E8", marginTop: 4, fontSize: 13 },
  closeBtn: {
    alignSelf: "flex-start",
    marginTop: 10,
    backgroundColor: "#C45C26",
    borderRadius: 8,
    paddingHorizontal: 14,
    paddingVertical: 8,
  },
  closeBtnText: { color: "#FFF", fontWeight: "700" },
  manualBox: {
    marginTop: 10,
    paddingTop: 10,
    borderTopWidth: 1,
    borderTopColor: "#2A4A66",
  },
  manualLabel: { color: "#E8B86D", fontSize: 13, fontWeight: "600", marginBottom: 8 },
  manualRow: { flexDirection: "row", gap: 8, alignItems: "center" },
  manualInput: {
    flex: 1,
    minWidth: 70,
    backgroundColor: "#0B1F33",
    color: "#F4F0E8",
    borderRadius: 8,
    paddingHorizontal: 10,
    paddingVertical: 8,
    borderWidth: 1,
    borderColor: "#2A4A66",
    fontSize: 15,
  },
  lotsInput: {
    width: 64,
    backgroundColor: "#0B1F33",
    color: "#F4F0E8",
    borderRadius: 8,
    paddingHorizontal: 6,
    paddingVertical: 8,
    borderWidth: 1,
    borderColor: "#2A4A66",
    fontSize: 15,
    textAlign: "center",
  },
  manualBtnRow: { flexDirection: "row", gap: 8, marginTop: 8 },
  buyBtn: {
    flex: 1,
    alignItems: "center",
    backgroundColor: "#B3402F",
    borderRadius: 8,
    paddingHorizontal: 14,
    paddingVertical: 9,
  },
  sellBtn: {
    flex: 1,
    alignItems: "center",
    backgroundColor: "#2E8B6F",
    borderRadius: 8,
    paddingHorizontal: 14,
    paddingVertical: 9,
  },
  manualBtnText: { color: "#FFF", fontWeight: "700", fontSize: 14 },
  manualOk: { color: "#3DDC97", marginTop: 8, fontSize: 12 },
  manualBad: { color: "#FF8F8F", marginTop: 8, fontSize: 12 },
  manualHint: { color: "#7A8B9A", marginTop: 8, fontSize: 11, lineHeight: 16 },
});

class AppErrorBoundary extends React.Component<
  { children: React.ReactNode },
  { message: string }
> {
  state = { message: "" };

  static getDerivedStateFromError(error: unknown) {
    return {
      message: error instanceof Error ? error.message : String(error),
    };
  }

  render() {
    if (this.state.message) {
      return (
        <SafeAreaView style={styles.root}>
          <Text style={styles.brand}>期货形态告警</Text>
          <Text style={styles.error}>{this.state.message}</Text>
        </SafeAreaView>
      );
    }
    return this.props.children;
  }
}

export default function Root() {
  return (
    <AppErrorBoundary>
      <App />
    </AppErrorBoundary>
  );
}
