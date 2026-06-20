import { createApp, computed, onMounted, ref, watch } from "https://unpkg.com/vue@3/dist/vue.esm-browser.prod.js";

const api = {
  async getMeta() {
    const response = await fetch("/api/meta");
    if (!response.ok) {
      throw new Error("讀取系統資料失敗");
    }
    return response.json();
  },

  async draw(payload) {
    const response = await fetch("/api/draw", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.detail || "抽取失敗");
    }
    return data;
  },
};

const TW_COUNTIES = [
  "基隆市",
  "台北市",
  "新北市",
  "桃園市",
  "新竹市",
  "新竹縣",
  "苗栗縣",
  "台中市",
  "彰化縣",
  "南投縣",
  "雲林縣",
  "嘉義市",
  "嘉義縣",
  "台南市",
  "高雄市",
  "屏東縣",
  "宜蘭縣",
  "花蓮縣",
  "台東縣",
  "澎湖縣",
  "金門縣",
  "連江縣",
];
const TW_COUNTY_SET = new Set(TW_COUNTIES);
const TW_COUNTY_ORDER = new Map(TW_COUNTIES.map((name, idx) => [name, idx]));

const appDefinition = {
  setup() {
    const meta = ref(null);
    const areas = ref([]);
    const counties = ref([]);

    const mode = ref("area");
    const selectedCounty = ref("");
    const selectedArea = ref("");
    const radiusKm = ref(2.0);

    const candidateInfo = ref("");
    const errorMessage = ref("");
    const loading = ref(false);
    const locating = ref(false);

    const winner = ref(null);
    const center = ref(null);

    const centerText = computed(() => {
      if (!center.value) {
        return "半徑抽取會優先使用你的目前定位（若失敗可點地圖設定）";
      }
      return `中心點：${center.value.lat.toFixed(5)}, ${center.value.lng.toFixed(5)}；半徑：${Number(radiusKm.value).toFixed(1)} km`;
    });

    const googleMapsUrl = computed(() => {
      if (!winner.value) return "";
      const name = String(winner.value.name ?? "").trim();
      const address = String(winner.value.address ?? "").trim();
      const queryText = [name, address].filter(Boolean).join(" ");
      if (queryText) {
        return `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(queryText)}`;
      }
      return `https://www.google.com/maps/search/?api=1&query=${winner.value.lat},${winner.value.lng}`;
    });

    const websiteUrl = computed(() => {
      const raw = String(winner.value?.website ?? "").trim();
      if (!raw) return "";
      if (/^https?:\/\//i.test(raw)) return raw;
      return `https://${raw}`;
    });

    const osmUrl = computed(() => {
      const osmId = String(winner.value?.osm_id ?? "").trim();
      if (!osmId) return "";
      return `https://www.openstreetmap.org/${encodeURI(osmId)}`;
    });

    const districtOptions = computed(() =>
      areas.value.filter((item) => item.county === selectedCounty.value),
    );

    let map = null;
    let centerLayer = null;
    let resultLayer = null;

    function splitAreaName(areaName) {
      const text = String(areaName ?? "").trim();
      if (!text || text === "未標註區域") {
        return { county: "未標註", district: "未標註區域" };
      }

      const match = text.match(/^(.+?[市縣])(.+)$/);
      if (match) {
        const county = String(match[1] ?? "").trim().replaceAll("臺", "台");
        const district = String(match[2] ?? "").trim();
        if (TW_COUNTY_SET.has(county) && district) {
          return { county, district };
        }
      }
      return { county: "未標註", district: text };
    }

    function buildCountyOptions(areaItems) {
      const grouped = new Map();
      for (const item of areaItems) {
        const current = grouped.get(item.county) ?? 0;
        grouped.set(item.county, current + Number(item.count || 0));
      }
      return Array.from(grouped.entries())
        .map(([name, count]) => ({ name, count }))
        .sort((a, b) => {
          const rankA = TW_COUNTY_ORDER.has(a.name) ? TW_COUNTY_ORDER.get(a.name) : 999;
          const rankB = TW_COUNTY_ORDER.has(b.name) ? TW_COUNTY_ORDER.get(b.name) : 999;
          if (rankA !== rankB) return rankA - rankB;
          return a.name.localeCompare(b.name, "zh-Hant");
        });
    }

    function updateAreaCandidateInfo() {
      if (mode.value !== "area") return;
      const match = areas.value.find((item) => item.name === selectedArea.value);
      candidateInfo.value = match ? `目前區域可抽取餐廳：${match.count} 間` : "";
    }

    function clampRadius(value) {
      if (!meta.value) return value;
      const min = Number(meta.value.min_radius_km);
      const max = Number(meta.value.max_radius_km);
      if (!Number.isFinite(value)) return min;
      return Math.max(min, Math.min(max, value));
    }

    function drawCenterAndRange() {
      if (!centerLayer) return;
      centerLayer.clearLayers();
      if (!center.value || mode.value !== "map") return;

      const radius = clampRadius(Number(radiusKm.value));
      radiusKm.value = radius;

      L.marker(center.value).addTo(centerLayer).bindPopup("範圍中心點");
      L.circle(center.value, {
        radius: radius * 1000,
        color: "#2f7d67",
        fillColor: "#2f7d67",
        fillOpacity: 0.12,
      }).addTo(centerLayer);
    }

    function drawWinnerMarker(item) {
      if (!resultLayer) return;
      resultLayer.clearLayers();
      if (!item) return;

      const marker = L.marker([item.lat, item.lng]).addTo(resultLayer);
      marker.bindPopup(`<b>${item.name}</b><br>地址：${item.address || "未提供"}`);
    }

    function updateMapViewport(item) {
      if (!map || !item) return;

      try {
        map.invalidateSize(false);

        if (mode.value === "map" && center.value) {
          const bounds = L.circle([center.value.lat, center.value.lng], {
            radius: Number(radiusKm.value) * 1000,
          }).getBounds();
          bounds.extend([item.lat, item.lng]);
          map.fitBounds(bounds.pad(0.15));
        } else {
          map.setView([item.lat, item.lng], 16);
        }
      } catch (err) {
        console.warn("Map viewport update failed:", err);
      }
    }

    function getCurrentPosition() {
      return new Promise((resolve, reject) => {
        if (!navigator.geolocation) {
          reject(new Error("此瀏覽器不支援定位"));
          return;
        }

        navigator.geolocation.getCurrentPosition(
          (pos) => {
            resolve({ lat: Number(pos.coords.latitude), lng: Number(pos.coords.longitude) });
          },
          (err) => reject(err),
          {
            enableHighAccuracy: true,
            timeout: 10000,
            maximumAge: 60000,
          },
        );
      });
    }

    async function locateMe(panToCenter = true, showError = true) {
      if (locating.value) return center.value;

      locating.value = true;
      try {
        const current = await getCurrentPosition();
        center.value = current;
        drawCenterAndRange();
        if (panToCenter && map) {
          map.setView([current.lat, current.lng], 15);
        }
        errorMessage.value = "";
        candidateInfo.value = "已取得目前定位。";
        return current;
      } catch (err) {
        if (showError) {
          errorMessage.value = "目前無法取得定位，請允許瀏覽器位置權限，或改用手動點地圖。";
        }
        return null;
      } finally {
        locating.value = false;
      }
    }

    function initMap() {
      const centerPoint = meta.value?.default_center ?? [25.033, 121.5654];
      const zoom = meta.value?.default_zoom ?? 12;

      map = L.map("map").setView(centerPoint, zoom);
      L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        attribution: "&copy; OpenStreetMap contributors",
      }).addTo(map);

      centerLayer = L.layerGroup().addTo(map);
      resultLayer = L.layerGroup().addTo(map);

      map.on("click", (event) => {
        center.value = { lat: event.latlng.lat, lng: event.latlng.lng };
        if (mode.value === "map") {
          drawCenterAndRange();
          candidateInfo.value = "已改用你手動指定的地圖中心點。";
          errorMessage.value = "";
        }
      });
    }

    async function drawRestaurant() {
      if (!meta.value || loading.value) return;

      loading.value = true;
      errorMessage.value = "";

      try {
        let payload;

        if (mode.value === "area") {
          if (!selectedArea.value) {
            throw new Error("請先選擇縣市與地區");
          }
          payload = {
            mode: "area",
            area: selectedArea.value,
          };
        } else {
          const located = await locateMe(false, true);
          if (!located && !center.value) {
            loading.value = false;
            return;
          }

          const radius = clampRadius(Number(radiusKm.value));
          radiusKm.value = radius;
          drawCenterAndRange();

          payload = {
            mode: "map",
            center_lat: center.value.lat,
            center_lng: center.value.lng,
            radius_km: radius,
          };
        }

        const result = await api.draw(payload);
        winner.value = result.winner;
        candidateInfo.value = `符合條件共 ${result.candidate_count} 間，已幫你隨機抽取 1 間。`;
        drawWinnerMarker(winner.value);
        requestAnimationFrame(() => updateMapViewport(winner.value));
      } catch (err) {
        winner.value = null;
        drawWinnerMarker(null);
        errorMessage.value = err.message || "抽取失敗";
      } finally {
        loading.value = false;
      }
    }

    watch(mode, async (value) => {
      candidateInfo.value = "";
      errorMessage.value = "";
      if (value === "map") {
        await locateMe(false, false);
        drawCenterAndRange();
      } else {
        if (centerLayer) {
          centerLayer.clearLayers();
        }
        updateAreaCandidateInfo();
      }
    });

    watch(radiusKm, () => {
      if (mode.value === "map") {
        drawCenterAndRange();
      }
    });

    onMounted(async () => {
      try {
        meta.value = await api.getMeta();
        areas.value = (meta.value.areas || []).map((item) => {
          const parsed = splitAreaName(item.name);
          return {
            ...item,
            county: parsed.county,
            district: parsed.district,
          };
        });
        counties.value = buildCountyOptions(areas.value);

        const defaultAreaName = meta.value.default_area || areas.value[0]?.name || "";
        const defaultAreaItem =
          areas.value.find((item) => item.name === defaultAreaName) || areas.value[0];

        selectedCounty.value = defaultAreaItem?.county || counties.value[0]?.name || "";
        selectedArea.value =
          defaultAreaItem?.name ||
          areas.value.find((item) => item.county === selectedCounty.value)?.name ||
          "";
        radiusKm.value = Number(meta.value.default_radius_km || 2);

        initMap();
        updateAreaCandidateInfo();
      } catch (err) {
        errorMessage.value = err.message || "初始化失敗";
      }
    });

    watch(selectedCounty, () => {
      const options = districtOptions.value;
      if (!options.length) {
        selectedArea.value = "";
        if (mode.value === "area") {
          candidateInfo.value = "此縣市目前沒有可抽取餐廳";
        }
        return;
      }

      if (!options.some((item) => item.name === selectedArea.value)) {
        selectedArea.value = options[0].name;
      } else {
        updateAreaCandidateInfo();
      }
    });

    watch(selectedArea, (value) => {
      if (mode.value !== "area") return;
      const match = areas.value.find((item) => item.name === value);
      if (match) {
        candidateInfo.value = `目前區域可抽取餐廳：${match.count} 間`;
      }
    });

    return {
      meta,
      areas,
      counties,
      districtOptions,
      mode,
      selectedCounty,
      selectedArea,
      radiusKm,
      candidateInfo,
      errorMessage,
      loading,
      locating,
      winner,
      centerText,
      googleMapsUrl,
      websiteUrl,
      osmUrl,
      locateMe,
      drawRestaurant,
    };
  },
};

function mountAppSafely() {
  const root = document.getElementById("app");
  if (!root) return;

  const originalMarkup = root.innerHTML;
  try {
    createApp(appDefinition).mount("#app");
  } catch (err) {
    console.error("Vue app mount failed:", err);
    root.innerHTML =
      `${originalMarkup}<p class="error">前端初始化失敗，請重新整理；若持續發生請開啟 Console 查看錯誤。</p>`;
  }
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", mountAppSafely, { once: true });
} else {
  mountAppSafely();
}
