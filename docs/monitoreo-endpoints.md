# Endpoints de monitoreo — ingeniería inversa

Contrato real de cada proveedor de plantas solares, sacado de tráfico HTTP real
(ejecutando el código del panel) y, para CSI, leyendo los bundles JS del portal.
**Solarman queda fuera de este documento a propósito.**

Tokens y claves en este documento están redactados: se leen del `.env`.

---

## Resumen

| Proveedor | Base | Auth | Listado | Plantas hoy |
|---|---|---|---|---|
| Noor / Weco | `noor.olpess-api.com` | token Bearer de `/api/login` | `POST /api/plant/homePlantPage` | 51 ✅ |
| Livoltek | `www.livoltek-portal.com` | `access_token` de `/nbp/login/operator` | `POST /ctrller-manager/powerstation/findAllNew` | 10 ✅ |
| Deye | `us1.deyecloud.com` | token Bearer (`DEYE_TOKEN`) | `POST /maintain-s/operating/station/v2/search` | 12 ✅ |
| CSI Solar | `sep-api.csisolar.com/api` + `smartenergy-gl.csisolar.com` | Bearer + **AES-128-ECB** en el login | `POST /bps/plant/page` | 0 ❌ |
| SolisCloud | `www.soliscloud.com:13333` | HMAC-SHA1 (`SOLIS_KEY_ID/SECRET`) | — sin credenciales | 0 ❌ |

---

## 1. Noor / Weco

**Base:** `https://noor.olpess-api.com`

### Login — `POST /api/login`

```json
{
  "email": "<NOOR_USUARIO>",
  "password": "<NOOR_CLAVE>",
  "phoneOSType": "Android 16",
  "system": "Android 16",
  "loginTime": "2026-12-12 09:21:04(UTC-04:00)",
  "mobileId": "<md5 cualquiera de 32 hex>",
  "encryption": "false"
}
```

Respuesta:

```json
{"success": true, "data": {"need2fa": false, "token": "<173 chars>"}}
```

> La contraseña va **en claro** (`encryption: "false"`). El `mobileId` es un hash
> fijo de 32 hexadecimales que se puede generar una vez y reutilizar.

### Listado — `POST /api/plant/homePlantPage`

```json
{"keyWord": "", "pageIndex": 1, "pageSize": 500}
```

Respuesta: `{success, errCode, errMessage, totalCount, pageSize, pageIndex, data[], notEmpty, totalPages, empty}`

Campos reales de cada planta en `data[]`:

| Campo | Tipo | Nota |
|---|---|---|
| `id` | int | id de planta (clave del panel) |
| `plantName` | str | nombre del cliente |
| `installationData` | str | fecha de instalación `YYYY-MM-DD` |
| `address` | str | `Dominican RepublicEspaillatMocaAutopista…` — **concatenado sin separadores** |
| `longitude` / `latitude` | **str** | vienen como texto, hay que convertir |
| `timeZoneStr`, `country`, `city`, `incomeUnit`, `plantPicturePath`, `smartSchedulingSupported` | varios | |

### Energía en vivo — `GET /api/plant/AggPlantEnergy/{plant_id}`

Devuelve solo 4 campos: `pvPower` (kW), `loadPower`, `pvDayEnergy` (Wh), `pvTotalEnergy` (kWh).

### Equipos — `GET /api/plant/getDeviceList/{plant_id}`

`[{id, alias, deviceSn, dataLoggerSn, dtc, children[], extra{}}]`
`dtc` determina qué endpoint de `home` hay que llamar.

### Detalle del inversor — `GET /api/home/<endpoint>/<device_sn>` según `dtc`

| dtc | Ruta |
|---|---|
| 101 | `/api/home/getThInverterHomeV2/{sn}` |
| otro | `/api/home/getMicInvHome/{sn}`, `/getTQInverterHomeV2/`, `/getSenergyHome/`, `/getStkHome/`, `/getMgrnInverterV2/` |

Campos completos del `home` (planta 210, inversor 6K):

```
pvPower, pvLine, pvLogo, pvTotalEnergy
loadPower, loadLine, loadLogo, loadTotalEnergy, internalLoadPower, externalLoadPower
gridPower, gridLine, gridLogo, gridChargeTotalEnergy, gridDisChargeTotalEnergy
batPower, batSoc, batLine, batLogo, batteryVoltage, batteryType,
batteryChargeTotalEnergy, batteryDisChargeTotalEnergy
generatorPower, generatorLogo, enableGenerator
evPower, evSoc, evSerialNumber, evCurrent, evLogo
systemState, systemStateStr, workModel, workModelStr, workModelNews, workModelStrNews
online, lastUpdateTime, deviceDesc, inverterType, solarTotalEnergy,
havePvInverter, haveReserve, reserveId, reserveChargeTime, showReserveWindow,
canBindParallel, preInstall, warmStatus
```

> **Importante:** Noor reporta energía **acumulada** (`*TotalEnergy`, en Wh) y
> potencia instantánea. No hay endpoint de "energía de hoy" en `home`; se
> calcula por diferencia de acumulados o con `energia_inversor`.

### Otras rutas

- `POST /api/home/getInverterHomeEnergyV2` — series día/mes/año, flujo sankey
- `POST /data/chart/getChartData` — gráfica cada 5 min, `type=1001`, 288 puntos/día
- `GET /api/home/getPlantErrorList` — alarmas
- `POST /api/upgrade/getUpgradeLogs` — firmware por serial

---

## 2. Livoltek

**Base:** `https://www.livoltek-portal.com`
Todo es `POST` con JSON a `/ctrller-manager/...`.

### Login — `POST /nbp/login/operator`

```json
{"login_account": "<LIVOLTEK_USUARIO>", "password": "<LIVOLTEK_CLAVE>",
 "language": "en", "image_code": "", "image_id": "", "device_type": 0}
```

Respuesta: `{msg_code, data: {access_token (296 chars), session_expiry_time, owner:{...}}}`

### Listado — `POST /ctrller-manager/powerstation/findAllNew`

Cuerpo `{}`. Respuesta `{code, data[], message, msgCode, msg_code, total}`.

Campos reales relevantes de `data[]`:

| Campo | Ejemplo | Nota |
|---|---|---|
| `id` | `102017` | id del site |
| `name` | `Supermercado Junior` | |
| `codeName`, `orgCode` | `DO0028EIPF(Genera Solar)` | |
| `customerName` | `Yunior1` | cliente |
| `adress` (**sin d**) | `La Vega` | ojo con la errata del campo |
| `latitude` / `longitude` | `18.466667` / `-69.95` | float, sí vienen |
| `pvCapacity` | `24` | **kWp** |
| `pvCapacityUnit` | `kWp` | |
| `totalCapacity` | `27` | |
| `batteryCapacity` | `0` | kWh |
| `batterySoc` | `0` | **casi siempre "0"**, no `null` |
| `currentPower` | `-9.09` | **negativo = exportando** |
| `todayPowerGeneration` | `5` | **kWh del día — el panel no lo lee** |
| `totalPowerGeneration` | `4036.4` | **kWh totales — el panel no lo lee** |
| `systemTypeName` | `Residential solar only` | |
| `timezoneName` | `Atlantic` | ¡`Canada/Atlantic`! ver nota abajo |
| `updateTime` / `updateTimeZone` | epoch ms / texto | |
| `status` | `1` | activo |

> **Bug detectado:** `todayPowerGeneration` y `totalPowerGeneration` **ya existen
> en el listado**. El código actual los ignora y reporta `pvDayEnergy: None` y
> `pvTotalEnergy: None` para las 10 plantas. No hace falta pedir nada más.
>
> **Ojo con la zona horaria:** el site dice `Atlantic` / `Canada/Atlantic`, que es
> UTC-4 en verano pero **UTC-3 en invierno** y no es la zona correcta para RD.

### Flujo en vivo — `POST /ctrller-manager/powerstation/queryPowerFlow/{id}`

```
pvPower 9.09 kW · loadPower 0 kW · gridActivePower -9.09 kW
acOutPower 9.09 kW · batteryPower 0 kW · batterySOC null · batteryVoltage null
dieselPower 0 · chargingRealTimePower 0 · meterStatus 1 · systemType 1
updateTime 1797081675000 · updateTimeZone "2026-12-12 09:21:15  Atlantic"
```

> **Bug confirmado:** aquí `loadPower: 0` y `acOutPower: 9.09`. La planta está
> generando 9.09 kW y el consumo se reporta 0 porque **no tiene medidor de carga**
> (`loadMeterStatus: null`). Mostrar "Consumo 0 kW" es mentir: hay que mostrar
> "sin medidor" cuando `loadMeterStatus` sea `null`.
>
> `batterySOC` llega `null` aunque `batteryCapacity` sea 0 → no hay batería.

### Serie de 5 min — `POST /ctrller-manager/sample/sampleByKeyCommon`

Claves: `"PV Power"`, `"Load Power"`, `"Grid Power"`. `timeType=0` (los 1/2/3
devuelven ceros). ~288 puntos/día.

### Otras

- `POST /ctrller-manager/powerstation/inverterSelect` — inversores del site
- `POST /ctrller-manager/alarm/findAllFilter` — alarmas
- `POST /ctrller-manager/homePage/deviceDatas?isUseChangeUnit=true` — totales
- `POST /ctrller-manager/powerstation/sitePieGraph` — reparto de energía del día

---

## 3. Deye

**Base:** `https://us1.deyecloud.com` (`DEYE_BASE`; `us1` = América)

### Listado — `POST /maintain-s/operating/station/v2/search?page=1&size=50`

```json
{"page": 1, "size": 50, "orderBy": "", "orderType": "", "stationStatus": []}
```

Respuesta: `{total, data: [{station: {...}, tags, following, inverterCount,
batteryCount, roleCode, vppJoined, ...}]}`

> **Ojo:** los datos vienen **anidados en `station`**, no en la raíz del elemento.

Campos reales de `station`:

| Campo | Ejemplo | Nota |
|---|---|---|
| `id` | `247072` | |
| `name` | `Frank Acevedo` | |
| `installedCapacity` | `12.0` | **kWp** |
| `generationPower` | `5.658` | **W** — el código divide /1000 → kW |
| `generationValue` | `6.1` | **kWh del día** |
| `generationTotal` | `3887.4` | **kWh totales** (el código divide /1000 → MWh) |
| `networkStatus` | `NORMAL` | |
| `businessWarningStatus` | `NORMAL` | |
| `operating` | `true` | |
| `locationAddress` | `Gurabo` | |
| `locationLat` / `locationLng` | float | **vienen, pero el panel los descarta (lat/lon = null)** |
| `type` | `HOUSE_ROOF` | |
| `gridInterconnectionType` | `BATTERY_BACKUP` | |
| `startOperatingTime` | epoch | |
| `lastUpdateTime` | epoch float | |
| `regionTimezone` | str | |
| `regionNationId`, `regionLevel1..5` | int | |
| `prYesterday` | null | |

> **Bug detectado:** `locationLat` / `locationLng` existen y el listado los tira
> a `latitud: None, longitud: None`. Deye sí tiene coordenadas.

### Otros endpoints

| Ruta | Uso |
|---|---|
| `POST /maintain-s/history/power/day/overview` `{stationIds:[id]}` | curva de 5 min del día |
| `POST /maintain-s/history/power/day` | histórico día a día |
| `POST /maintain-s/history/power/month` | histórico mes |
| `POST /maintain-s/history/power/year` | histórico año |
| `POST /maintain-s/operating/station/generation/summary` | totales de la cuenta |
| `POST /fast/system` (u similar) | consumo, red y SOC de batería |

---

## 4. CSI Solar (Canadian Solar SmartEnergy) ❌

Este es el único que **no se puede usar hoy**. Lo que sigue es el contrato
completo, ya descifrado, para cuando haya credenciales válidas.

### Arquitectura

El portal tiene **dos orígenes distintos**:

| Origen | Papel |
|---|---|
| `https://smartenergy-gl.csisolar.com` | front (Vue + webpack) — `/dist/index.html`, `/dist/js/*.js` |
| `https://sep-api.csisolar.com/api` | API real |

### Cabeceras de toda petición

```js
// interceptores de axios en el bundle (chunk b775)
baseURL = "https://sep-api.csisolar.com/api"
Authorization = "Bearer " + (localStorage.getItem("token") || "")
Accept-Language = localStorage.getItem("lang")
appVersion      = localStorage.getItem("appVersion") || "aaa"
```

En Python además conviene mandar `Origin: https://smartenergy-gl.csisolar.com`
y `Referer: …/dist/index.html`.

### ⚠️ El login cifra la contraseña con AES — y el código actual NO lo hace

Esto es lo que rompe `csisolar.login()`. Del bundle `app.5f136bbd.js`, módulo `dfa9`:

```js
const c = CryptoJS.enc.Utf8.parse("PAW_KEY_XU123456");  // clave
const l = CryptoJS.enc.Utf8.parse("PAW_KEY_XU789456");  // iv (ECB lo ignora)

function cifrar(texto) {
  const t = CryptoJS.enc.Utf8.parse(texto);
  const o = CryptoJS.AES.encrypt(t, c, {
    iv: l,
    mode: CryptoJS.mode.ECB,        // ← AES-128-ECB
    padding: CryptoJS.pad.Pkcs7
  });
  return o.toString();              // Base64
}
```

- Clave: `PAW_KEY_XU123456` → **16 bytes = AES-128**
- Modo: **ECB** (el IV está declarado pero ECB no lo usa)
- Padding: PKCS7 · Salida: **Base64**

Equivalente en Python:

```python
import base64
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

CLAVE = b"PAW_KEY_XU123456"

def cifrar_clave(texto: str) -> str:
    p = padding.PKCS7(128).padder()
    datos = p.update(texto.encode()) + p.finalize()
    c = Cipher(algorithms.AES(CLAVE), modes.ECB()).encryptor()
    return base64.b64encode(c.update(datos) + c.finalize()).decode()
```

**Vector de verificación** (calculado con Node y comprobado):

| Texto | AES-128-ECB Base64 |
|---|---|
| `hola` | `86rUUkxSoDZEVyjYB38EQA==` |
| `password` | `5MgAg/IWp7I1lujOtGk56Q==` |

Necesita `pip install cryptography` (no está en `requirements.txt`).

### Login — `POST /ups/user/login`

Del chunk `chunk-326c4b3d.8daa6529.js`:

```js
async userLogin() {
  const t = localStorage.getItem("server") || "domestic";
  let e = {
    username: this.formItem.username,
    password: Object(i["c"])(this.formItem.password),   // ← AES de arriba
    region: (Q["a"]?.[t]) || null
  };
  return this.$axios.post("/ups/user/login", e);
}
```

Cuerpo:

```json
{"username": "<CSI_USUARIO>", "password": "<AES-128-ECB Base64>", "region": "GLOBAL"}
```

`region` sale del mapa `server` (`domestic` por defecto → `GLOBAL` para la
instancia internacional).

### Clave de firma — `POST /ups/user/get`

El portal guarda en `localStorage["sign"]` una clave HMAC que se pide **antes**
del login:

```js
fe = () => { l["a"].getHMacKey().then(e => localStorage.setItem("sign", e.data.data)) }
// getHMacKey() { return post("ups/user/get") }
```

La clave por defecto hardcodeada en el bundle (si el endpoint falla) es
`b06c75b58d1701ff470119a4114f8b45`. Se usa en el módulo `dfa9`:

```js
const _ = localStorage.getItem("sign") || "b06c75b58d1701ff470119a4114f8b45";
s = e => { const a = HmacMD5(e, _); return Hex.stringify(a); }   // ← HMAC-MD5 hex
```

> Es una firma **HMAC-MD5 en hexadecimal** con la clave `sign`. En el código
> actual de `csisolar.py` no se usa en ningún sitio.

### Listado — `POST /bps/plant/page`

```json
{"currentPage": 1, "pageSize": 200, "data": {}}
```

Respuesta: `{code, data: {records: [...], total}, msg}`

Campos de cada planta (según `app/csisolar.py`):

`plantId, plantName, capacity, allDeviceOnLine, realTimePower, dayElectric,
totalElectric, address, lastReportTime, latitude, longitude`

> El campo `address` **suele ser un enlace de Google Maps**, no una dirección.

### Ficha — `GET /bps/plant/detail?plantId={id}`

Esta sí trae `address` limpia, `latitude`, `longitude`.

### Curva — `POST /bps/data/search`

```json
{"plantId": <id>, "period": 1, "itemKeys": [...], "time": "<fecha>"}
```

Claves de serie: `plant_apo` (solar W), `load_p` (consumo W), `meter_p` (red W),
`storage_p` (batería W). **El portal NO expone SOC.** En esta cartera `meter_p`
y `storage_p` llegan siempre en `null` (inversores sin medidor).

### Otras rutas encontradas en los bundles

`/bps/init/dataTransferAfterLogin`, `/bps/plant/authority`,
`/ups/user/personalInfo`, `/ups/user/refreshToken`, `/ups/user/getSettings`,
`/ups/user/logout`, `/ups/user/resetPwd`, `/ups/user/updatePwd`,
`/ups/organization/register`, `/ups/odm/all`, `/ups/user/checkValidateCode`,
`/ups/user/sendValidateCode`, `/ups/user/visitor`, `/ups/user/page`,
`/ups/user/queryGrantInfo`

### Estado real de la cuenta

| Intento | Resultado |
|---|---|
| `CSI_TOKEN` del `.env` (235 chars, vigente en forma) contra `/bps/plant/page` | `{"code":401,"msg":"账号未认证"}` |
| `POST /ups/user/login` con la clave sin cifrar | `{"code":506,"msg":"账号或密码不正确,还可以尝试4次"}` |
| `POST /ups/user/login` con la clave **cifrada** en AES | `{"code":506,"msg":"账号或密码不正确,还可以尝试3次"}` |

**Conclusión:** el cifrado ya es correcto (idéntico al portal), así que el 506 no
viene del algoritmo: **la contraseña de `CSI_CLAVE` no es la de esa cuenta**, o
la cuenta no es de la región `GLOBAL`. Quedan **3 intentos** antes del bloqueo —
no se debe reintentar sin corregir antes el `.env`.

### Lo que hay que arreglar

1. `csisolar.login()` debe cifrar la contraseña (hoy manda texto plano).
2. Debe pedir `POST /ups/user/get` y guardar la clave `sign`.
3. Hoy, si el `.env` trae `CSI_TOKEN`, `login()` **lo devuelve directo** y nunca
   intenta autenticarse — por eso el token vencido nunca se renueva. Hay que
   quitar el `if directo: return directo` (o usarlo solo como último recurso).
4. `lista_plantas()` devuelve `[]` en silencio si `code != 200`. Debe lanzar
   error y registrarlo en Actividad.

---

## 5. SolisCloud ❌

Sin credenciales en el `.env` (`SOLIS_KEY_ID` / `SOLIS_KEY_SECRET` vacíos).

**Base:** `https://www.soliscloud.com:13333`
**Auth:** HMAC-SHA1 a nivel de usuario (no caduca como las cookies del portal).
No se puede mapear el listado sin las claves.

Según `app/solis.py`:

- `POST /api/v1/userStationList` — listado (`pageNo`, `pageSize`)
- `POST /api/v1/stationDetail`
- Serie del día con `familyLoadPower` (consumo), `psum` (red), `pbattery` (batería)

Se activa en el portal: *Servicio → Gestión de API → Activar*.

---

## Deuda detectada al mapear

| # | Proveedor | Qué se pierde | Dónde |
|---|---|---|---|
| 1 | Livoltek | `todayPowerGeneration` y `totalPowerGeneration` del listado → `pvDayEnergy`/`pvTotalEnergy` en `None` | `_livoltek_listado()` |
| 2 | Livoltek | `loadPower: 0` mostrado como consumo real cuando `loadMeterStatus` es `null` | `_detalle_livoltek()` |
| 3 | Livoltek | `queryPowerFlow` trae `Load Power` y `Grid Power` pero la gráfica solo dibuja `PV Power` | `CAMPOS_LIVOLTEK` |
| 4 | Deye | `locationLat` / `locationLng` descartados → el mapa no lo ubica | `_deye_listado()` |
| 5 | Deye | `batteryCount` y `inverterCount` del listado no se usan | `_deye_listado()` |
| 6 | CSI | login nunca cifra la contraseña ni pide `sign` | `csisolar.login()` |
| 7 | CSI | `CSI_TOKEN` fijo corta la renovación; token vencido nunca se refresca | `csisolar.login()` |
| 8 | CSI | `code != 200` devuelve `[]` sin log | `csisolar.lista_plantas()` |
| 9 | CSI, Solis | nombres de campo distintos (`consumoPower`, `redPower`, `bateriaPower`) que el front ignora | `monitoreo.html` |
