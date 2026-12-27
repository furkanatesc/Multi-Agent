# Orchestra node kurulumu

Node, bir makinedeki servis klasörlerinde ajanları (Claude Code) hub adına çalıştıran
arka plan sürecidir (`python -m src.orchestra.node`). Hub'dan istek çeker (`claim`),
izin kapısı (gate) arkasında çalıştırır, sonucu hub'a bildirir. Mimari: 
`docs/superpowers/specs/2026-12-22-cross-service-orchestration-design.md`, plan:
`docs/superpowers/plans/2026-12-24-orchestra-p2-node.md`.

> ⚠️ **Kritik makinede (hastane PC'si vb.) node'u, operatör politikaları
> (`policy`, `read_commands`, `action_commands`, `automatic_actions`, bütçeler)
> ayarlamadan ÇALIŞTIRMAYIN.** Politikasız bir node yanlış yapılandırılmış
> izinlerle gerçek servis klasörlerinde komut çalıştırabilir. Önce hub'da
> `orchestra.yaml` ile politikaları belirleyin, sonra node'u açın. (Onayları ve
> politikaları gösterecek **dashboard P3'te gelecek**; P2'de onaylar hub'ın
> operatör API'si üzerinden verilir: `POST /api/orchestra/requests/{id}/decision`.)

## 1. Kurulum

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -e .[node]
```

`[node]` extra'sı `mcp` ve `claude-agent-sdk` paketlerini kurar.

- `mcp` yoksa CLI çalıştırmalarında ajanın `orchestrator` araçları (ask, notify,
  request_change, …) olmaz; node yine çalışır ama ajan başka servislerle konuşamaz.
- `claude-agent-sdk` yalnız `RUNTIME=sdk` için gerekir.
- Hub'ın hazır olduğunu varsayıyoruz (`README.md` → "Orchestra hub").

### Claude Code CLI sürümü

`RUNTIME=cli` için `claude` CLI'ı kurulu ve **giriş yapılmış** olmalı. Node açılışta
`claude --help` çalıştırır ve şu bayrakların varlığını zorunlu tutar:
`--setting-sources` ve `--strict-mcp-config`. Biri yoksa node **başlamaz**
(çıkış kodu 2, mesaj hangi bayrağın eksik olduğunu söyler). Çözüm: Claude Code'u
güncelleyin (`claude update`, ya da kurulum yönteminize göre `npm install -g
@anthropic-ai/claude-code@latest`), sonra tekrar deneyin. `claude` PATH'te değilse
`ORCHESTRA_NODE_CLAUDE_PATH` ile tam yolu verin.

## 2. Ortam değişkenleri (`ORCHESTRA_NODE_*`)

| Değişken | Zorunlu | Anlamı |
|---|---|---|
| `ORCHESTRA_NODE_NAME` | evet | `orchestra.yaml` içindeki `nodes[].name` ile aynı |
| `ORCHESTRA_NODE_HUB_URL` | evet | `http(s)://` + loopback veya özel LAN adresi (10/8, 172.16/12, 192.168/16); başka host reddedilir |
| `ORCHESTRA_NODE_TOKEN` | evet | node'un bearer token'ı, en az 32 karakter |
| `ORCHESTRA_NODE_WORKTREE_ROOT` | evet | `change` çalıştırmalarının git worktree'lerinin kökü (servis klasörlerinin DIŞINDA) |
| `ORCHESTRA_NODE_RUNTIME` | evet | `cli` veya `sdk` (bkz. §4) |
| `ORCHESTRA_NODE_MAX_PARALLEL` | hayır | 1..4, varsayılan **2** (paralel claim döngüsü; servis başına yine aynı anda tek istek) |
| `ORCHESTRA_NODE_CLAUDE_PATH` | hayır | `claude` yürütülebilirinin yolu, varsayılan `claude` |
| `ORCHESTRA_NODE_MODEL` | hayır | model adı; boşsa CLI/SDK varsayılanı |
| `ORCHESTRA_NODE_MAX_TURNS` | hayır | ajan tur sınırı, varsayılan 40 |

Yanlış/eksik değişken node'u düşürür (çıkış kodu 2); hata mesajı değişken adını söyler,
değerini asla yazmaz. Node, token'ı okuduktan sonra kendi ortamından siler.

**Neden `MAX_PARALLEL=2`:** tek claim döngüsüyle, bir ajan aynı node'daki başka bir
servise `ask` sorduğunda cevabı üretecek döngü kalmaz; soru çalıştırma boyunca
yanıtsız kalır (`pending: <id>`). Pilotta üç servis tek node'da olduğundan varsayılan
2'dir. `1` yalnız tek servisli node'lar için uygundur; servis başına tek istek kuralı
her değerde geçerlidir.

## 3. Node token'ı ve hub'a SHA-256'sı

Token'ı rastgele üretin (en az 32 karakter) ve yalnız SHA-256'sını hub'a yazın;
hub token'ın kendisini hiç görmez:

```powershell
$token = python -c "import secrets;print(secrets.token_urlsafe(48))"
python -c "import hashlib,sys;print(hashlib.sha256(sys.argv[1].encode()).hexdigest())" $token
```

Çıkan 64 hex karakteri `orchestra.yaml` içinde ilgili node'a koyun, hub'ı yeniden
başlatın:

```yaml
nodes:
  - name: hastane-pc
    os: windows
    billing: subscription
    token_sha256: "<64 küçük harf hex>"
```

`$token` değerini `ORCHESTRA_NODE_TOKEN` olarak node'a verin (örn. servis ortamı veya
`setx`; komut geçmişine/loga yazmayın). `token_sha256` olmayan node'un tüm istekleri
401 alır.

## 4. Runtime seçimi: `cli` mı `sdk` mı

- **`cli` (abonelik; hastane için önerilen):** `claude` ile giriş yapılmış hesabın
  aboneliği kullanılır, ayrı API anahtarı gerekmez. Node `ANTHROPIC_API_KEY` /
  `ANTHROPIC_AUTH_TOKEN` değişkenlerini kendi ortamından siler. Hub'da node'un
  `billing: subscription` olması (token tavanları) beklenir.
- **`sdk` (API):** node'un ortamında `ANTHROPIC_API_KEY` bulunmalı (yoksa node
  başlamaz). Bu anahtar Agent SDK'nın başlattığı CLI'a verilir ve **ajanın kabuk
  komutlarından görülebilir kalır** — hastane gibi hassas makinelerde `cli` tercih
  edin. `billing: api` (USD tavanları) ile eşleşir.

Her iki runtime'da da her araç çağrısı node'un izin kapısından (PreToolUse gate)
geçer; kapı hata durumunda **reddeder** (fail-closed).

## 5. `orchestrator` MCP sunucusunu kullanıcı kapsamında kaydetmek

Kendi etkileşimli Claude Code oturumlarınızın da `ask`, `notify`, `request_change`,
`handoff`, `search_memory`, `record_decision`, `propose_contract` araçlarını
kullanabilmesi için (node çalıştırmalarında MCP sunucusunu node kendisi başlatır):

Yalnız **mutlak yollu** biçimi kullanın (Claude Code MCP sunucusunu oturumun
çalışma klasöründe, yani servis klasöründe başlatır; `-m src...` biçimi orada
`src` paketini bulamaz):

```powershell
claude mcp add --scope user orchestrator -- "C:\yol\venv\Scripts\python.exe" -I "C:\yol\Multi-Agent\src\orchestra\node\mcp_entry.py"
```

Sunucu `ORCHESTRA_NODE_*` değişkenlerini kullanıcı ortamından okurken göndereni
(servis) oturumun çalışma klasöründen çözer; kayıtlı bir servis klasöründe değilse
araçlar `not a registered service folder` döner.

> ⚠️ **Bilinen sınırlama — kullanıcı kapsamında node token'ı. Hastane PC'sinde bunu
> yapmayın.** Kullanıcı kapsamındaki MCP sunucusu ve §6'daki observe hook'u, node
> token'ını (`ORCHESTRA_NODE_TOKEN`) etkileşimli kullanıcının ortamında ister
> (`setx`). O kullanıcının **her** oturumu ve her kabuk komutu bu token'la node
> *olarak* davranabilir: istek claim edebilir, rapor gönderebilir. Node
> çalıştırmalarında bu sorun yoktur (token ajana verilmez, §9.8). Kalıcı çözüm —
> claim hakkı olmayan, yalnız gözlem/araç kapsamlı ayrı bir token — P3'e
> ertelendi (`docs/03_roadmap.md`). O zamana dek §5/§6'yı yalnız kişisel geliştirme
> makinesinde kullanın.

## 6. Geçiş (observe) hook'u — kullanıcı kapsamı

Bugünkü yerel `SendMessage` trafiği için hook, hub'a yalnızca **metaveri** gönderir:
gönderen servis (hook'un `cwd`'sinden çözülür), hedef etiketi, yön (`out`/`in`),
zaman, gövdenin UTF-8 bayt uzunluğu ve SHA-256'sı. **Mesaj metni hiçbir zaman
gönderilmez, saklanmaz, loglanmaz.** `in` yönünde "gövde", `<cross-session-message
from="...">` etiketinin **içindeki** metindir (etiketin kendisi hariç); özellik sırası
ve tırnak türü önemli değildir, `from` yoksa/boşsa hiçbir şey gönderilmez. Hook her
zaman `0` ile çıkar, stdout'a hiçbir şey yazmaz, toplam 3 sn sınırı vardır ve her
hatayı yutar; kullanıcı oturumunu asla engellemez. Geçerli ayar yoksa sessizce çıkar.

Hook, kullanıcının kendi oturumunda çalışır (node çalıştırmalarında değil); bu yüzden
`ORCHESTRA_NODE_*` değişkenlerini (özellikle `ORCHESTRA_NODE_TOKEN`) kullanıcı ortam
değişkenleri olarak istemelidir (`setx` ile tanımlayıp oturumu yeniden başlatın).
**§5'teki uyarı burada da geçerlidir: hastane PC'sinde bunu yapmayın.**

`~/.claude/settings.json` (kullanıcı kapsamı) içine, **mutlak** python ve betik
yoluyla ekleyin (`-I`: `PYTHONPATH`/kullanıcı site-packages'a bağımlılık yok; JSON'da
ters bölüler çiftlenir):

```json
{
  "hooks": {
    "PostToolUse": [
      {
        "matcher": "SendMessage",
        "hooks": [
          {
            "type": "command",
            "command": "\"C:\\yol\\Multi-Agent\\venv\\Scripts\\python.exe\" -I \"C:\\yol\\Multi-Agent\\src\\orchestra\\node\\observe_hook.py\"",
            "timeout": 5
          }
        ]
      }
    ],
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "\"C:\\yol\\Multi-Agent\\venv\\Scripts\\python.exe\" -I \"C:\\yol\\Multi-Agent\\src\\orchestra\\node\\observe_hook.py\"",
            "timeout": 5
          }
        ]
      }
    ]
  }
}
```

## 7. Doküman izleyici

Node, **kendi** servislerinin `docs` glob'larını (`orchestra.yaml`, varsayılan
`CLAUDE.md`) servis klasörü altında genişletir ve değişen dosyaları 300 sn'de bir hub
belleğine gönderir. Başka node'un servis yoluna dokunmaz; servis klasörü dışına çıkan
glob'lar, symlink/junction'lar, `.git` içi, 1 MB üstü ve UTF-8 olmayan dosyalar
atlanır. Son SHA-256 bellekte tutulur; node yeniden başlayınca her şey bir kez
yeniden gönderilir. `memory: exclude` servislerin dokümanları hub'da saklanmaz.

## 8. Windows servisi olarak çalıştırma

**Önce §9'daki güvenlik önlemlerini ve politikaları tamamlayın.** Sonra:

- **NSSM:**
  ```powershell
  nssm install OrchestraNode "C:\yol\Multi-Agent\venv\Scripts\python.exe" -m src.orchestra.node
  nssm set OrchestraNode AppDirectory "C:\yol\Multi-Agent"
  nssm set OrchestraNode ObjectName ".\orchestra-node" <parola>
  nssm set OrchestraNode AppEnvironmentExtra ORCHESTRA_NODE_NAME=hastane-pc ORCHESTRA_NODE_HUB_URL=http://192.168.1.10:8000 ORCHESTRA_NODE_WORKTREE_ROOT=D:\orchestra-wt ORCHESTRA_NODE_RUNTIME=cli
  nssm edit OrchestraNode
  nssm set OrchestraNode AppExit Default Restart
  nssm start OrchestraNode
  ```
  **Token komut satırına yazılmaz** (komut geçmişi, PowerShell transkriptleri ve süreç
  listeleri onu saklar). `nssm edit OrchestraNode` ile açılan pencerenin
  *Environment* sekmesine `ORCHESTRA_NODE_TOKEN=<token>` satırını elle ekleyin. NSSM
  bunu servisin kayıt defteri anahtarında
  (`HKLM\SYSTEM\CurrentControlSet\Services\OrchestraNode\Parameters`) tutar:
  o anahtarı yalnız yöneticilerin okuyabildiğini doğrulayın ve token'ı başka bir
  yerde (not, betik, `setx`) saklamayın. **Dikkat:** sonradan çalıştırılan bir
  `nssm set OrchestraNode AppEnvironmentExtra …` listenin **tamamını** değiştirir,
  token satırı dahil; böyle bir değişiklikten sonra token'ı `nssm edit` ile yeniden
  ekleyin.
- **Görev Zamanlayıcı:** "Bilgisayar açıldığında" tetikleyicili, ayrı kullanıcı hesabıyla
  "kullanıcı oturum açmış olsun veya olmasın" çalışan, "başarısız olursa yeniden
  başlat" seçili bir görev; eylem: `python.exe -m src.orchestra.node`, başlangıç
  klasörü repo kökü.

Çıkış kodları: `0` normal durdurma, `1` hub token'ı reddetti (`node_unauthorized`),
`2` yapılandırma/CLI hatası. Ctrl+C / durdurma: node yeni istek almaz, süren çalıştırmalar
raporlanınca kapanır; ikinci Ctrl+C anında keser.

## 9. Güvenlik notları ve bilinen sınırlamalar

1. **Hastane / kritik makineler — ayrı Windows kullanıcısı.** Ajanın kabuk komutları
   node'un işletim sistemi kullanıcısıyla çalışır; ortam değişkeni temizliği süreç
   belleğini temizlemez. Node'u **ayrı, kısıtlı bir Windows hesabı** altında çalıştırın;
   bu hesabın yalnızca servis klasörlerine ve worktree köküne erişimi olsun (başka
   kullanıcı profillerine, `~/.claude` ayarlarınıza, hasta verisine erişimi olmasın).
   Politikaları ayarlamadan kritik makinede çalıştırmayın.
2. **`read_commands` tam komut olmalı.** Bu listedeki komutlar hub'a sorulmadan
   çalışır ve kapının **yol sınırlamasını atlar** (komut argümanları denetlenmez).
   Bu yüzden hub yalnız **tam metinleri** kabul eder: `*`, `?` veya `[` içeren bir
   desen yapılandırma hatasıdır. `git log*` aynı zamanda `git log --output=x` (dosya
   yazar), `Get-Content *` ise servis dışındaki ve UNC (`\\sunucu\pay`, SMB/NTLM
   sızıntısı) yolları okurdu. Örnek: `git status`, `git log -n 20 --oneline`,
   `git diff --stat`. (`action_commands` / `automatic_actions` glob kullanabilir.)
3. **Bilinen sınırlama — `automatic` politikası.** `automatic` altında, `action_commands`
   ile eşleşmeyen yeniden ifade edilmiş bir restart/deploy/send komutu düz komut olarak
   çalışır (P0 politika tasarımı). Bunun önemli olduğu servislerde `approved` kullanın.
4. **Bilinen sınırlama — worktree ve bağlantılar.** İçinde link/junction bulunan
   worktree teslim edilmez (reddedilir); tipik örnek pnpm/npm `node_modules`.
   Ajanlar `change` çalıştırmalarında paket kurulumu yapmamalı (P3'te yeniden
   değerlendirilecek).
5. **Plan ve değişiklik farklı durumları görür.** `plan` çalıştırması servisin
   çalışma kopyasında (commit'lenmemiş değişiklikler **dahil**) yapılır; onaylı
   `change` çalıştırması ise `HEAD`'den açılan yeni bir worktree'de başlar
   (commit'lenmemiş değişiklikler **yok**). Plan yazılmadan önce çalışma kopyasını
   commit'leyin ya da temiz tutun. Plan hedefleri node'da normalleştirilir: düzenleme
   hedefi servis köküne göre ileri eğik çizgili göreli yoldur (`src/app.py`),
   servis dışına çıkan hedef planı reddeder (`target_outside_service`); komutlar
   boşlukları sadeleştirilerek eşlenir.
6. **Bütçe tavanları.** Token tavanları (istek başına ve günlük) yalnız **girdi +
   çıktı** token'larını sayar; önbellek (cache) token'ları kaydedilir ve gösterilir
   ama tavana sayılmaz (Claude Code her turda on binlerce önbellekli token'ı yeniden
   okur). USD tavanları tam fiyatlı maliyeti (önbellek dahil) kullanır.
7. **Servis yolu git deposunun kökü olmalı.** `change` çalıştırmaları için
   `orchestra.yaml`'daki servis `path`'i bir git deposunun **kök** klasörü olmalıdır;
   depo içindeki bir alt klasör (monorepo servisi) worktree oluştururken
   `service_not_repo_root` ile reddedilir (alt klasör servisleri P3'e ertelendi).
8. **Token ajana verilmez.** Node token'ı ajanın ortamına geçmez; ajan araçları node'un
   loopback relay'i üzerinden çalışır. Gate hook'u ve MCP sunucusu mutlak betik yoluyla
   (`python -I`) başlatılır, `PYTHONPATH`'e dayanmaz.
9. **Bilinen sınırlama — kullanıcı kapsamı.** §5/§6 node token'ını etkileşimli
   kullanıcının ortamına koyar; hastane PC'sinde yapmayın (ayrıntı §5).
10. **Bilinen sınırlama — geç gelen hub onayı.** `authorize` 4 sn bütçesinden sonra
   gelen bir hub izni atılır (ajan reddedilir); ama hub o sırada tek seferlik bir
   aksiyon onayını tüketmiş olabilir. Bu durumda operatör aksiyonu yeniden onaylar.
11. **Veritabanı — migration 004.** `004_orchestra_node` yayın öncesi yerinde
   değiştirildi; 004'e zaten yükseltilmiş bir veritabanında önce
   `alembic downgrade 003_orchestra`, sonra `alembic upgrade head` çalıştırın.
12. **Loglar.** Node gövde, token, prompt, araç girdisi veya dosya içeriği loglamaz;
   hata günlüklerinde yalnız istisna sınıf adı bulunur.
