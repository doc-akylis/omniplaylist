# OMNIPLAYLIST 2.2 — RELATÓRIO DE HARDENING, CORREÇÃO E VALIDAÇÃO INDEPENDENTE

**Versão validada:** `2.2.0` (`APP_VERSION = "2.2.0"`, schema SQLite `LATEST_SCHEMA_VERSION = 4`)  
**Branch:** `main`  
**Commit base (inicial):** `aa30549`  
**Último commit de código:** `a2e6d5c` (precedido de `00866c1`, `a68f0f4`, `bff173c`, `fcda7b5`, `ce7b68c`; seguido pelo commit desta documentação)  
**Data da validação:** 2026-11-28  

---

## 1. Resumo executivo

### Estado inicial (baseline em `aa30549`)
- **Exposição e controle de acesso:** ausência de camada centralizada de autenticação administrativa e CSRF para rotas mutáveis/destrutivas e WebSockets; políticas de bind local vs LAN e status de exposição não centralizados em um endpoint de segurança dedicado.
- **Segredos e backups:** fluxo de credenciais de provedores sem lista branca estrita, mascaramento padronizado ou lock atômico entre processos; backups sem denylist explícita de credenciais/tokens nem fallback atômico sob contenção WAL no Windows.
- **SSRF e streaming local:** streaming e leitura local de áudio sem proteção unificada contra path traversal, symlinks externos e cabeçalhos/conteúdo não-áudio; clientes HTTP sem transporte com pinagem DNS+IP integrada em redirecionamentos.
- **Banco de dados:** ausência de versionamento formal de schema (`schema_migrations` + `PRAGMA user_version`), validação pós-migração, snapshot pré-migração e reciclagem de conexões em pool para garantir `PRAGMA foreign_keys = ON`.
- **Engines e provedores:** falhas em resolução do FFmpeg via WinGet no Windows; `AmazonMusicProvider` retornando dados sintéticos; `LoudnessEngine` e `AudioQualityIntelligenceEngine` com risco de métricas simuladas na ausência de arquivo/FFmpeg; `TrackMatcher`, `SourceQualityComparator`, `UpgradeEngine`, `DownloadStudio` e `Deduplicator` com lacunas em divergência de ISRC/versão, rollback de substituição atômica e preservação de metadados.
- **Frontend e CI:** 17 avisos `oxlint` e ausência de limiter master Web Audio, recuperação automática de `AudioContext`, transporte CSRF e pipeline CI automatizado no repositório.

### Estado final validado
- **Segurança crítica end-to-end:** servidor configurado por padrão em `127.0.0.1` (`exposure_mode = LOCAL_ONLY`, `DEBUG = False`), controle administrativo via `AdminTokenManager` + sessões HMAC-SHA256 + proteção CSRF double-submit e verificação de `Origin`/`Referer`, validação/escrita atômica de `.env`, streaming restrito a `authorized_media_dirs()`, backups isentos de segredos com SHA-256 + `PRAGMA integrity_check` + rollback de restauração, e transporte `SSRFSafeAsyncTransport` / `SSRFSafeSyncTransport`.
- **Banco e dados do usuário preservados:** schema na versão `4` (`v1`→`v4`), `PRAGMA foreign_keys = ON` imposto por `configure_sqlite_engine` com `.dispose()` de pool, backup pré-migração gerado em `backups/pre_migration/omniplaylist_v0_to_v4_20261128_234741.db`, e banco local `omniplaylist.db` íntegro (`PRAGMA integrity_check == ok`, 1 faixa preservada).
- **Qualidade de código e build:** **132/132 testes Pytest aprovados em 38,20s** (31 arquivos de teste, incluindo 5 novas suítes de hardening e regressão), **0 erros no Ruff** (`ruff check --no-cache .`), **0 avisos/erros no oxlint**, **0 erros no `tsc -b --noEmit`**, **0 vulnerabilidades críticas/altas no `npm audit`**, `pip check` limpo e **smoke test HTTP ao vivo** validado na porta `127.0.0.1:18765`.

---

## 2. Problemas encontrados

| ID | Severidade | Arquivo | Linha | Descrição | Impacto | Correção realizada |
|---|---|---|---|---|---|---|
| SEC-01 | Crítica | `app/config.py` / `app/core/auth.py` | `config.py:62-76`, `auth.py:86-231` | Rotas administrativas, destrutivas e WebSockets careciam de autenticação local unificada, controle de exposição LAN e CSRF | Qualquer página ou host local/LAN podia alterar credenciais, apagar/restaurar dados e operar jobs | `effective_bind_host()` (`127.0.0.1` default, `ALLOW_LAN=False`, `DEBUG=False`), `AdminTokenManager`, cookies HMAC `HttpOnly`, double-submit `X-CSRF-Token`, `is_same_origin`, `require_admin` e `verify_websocket_access` |
| SEC-02 | Crítica | `app/api/v22_routes.py` / `app/core/credentials.py` | `v22_routes.py:161`, `credentials.py:17-112` | Persistência de credenciais em `/api/sources/credentials` sem allowlist estrita, sanitização, lock concorrente e mascaramento | Risco de corrupção do `.env`, injeção de variáveis arbitrárias ou vazamento de segredos | Criado `app/core/credentials.py` com allowlist de 16 chaves, limite 512 chars, bloqueio de caracteres de controle/aspas, lock entre processos, escrita atômica (`fsync` + `os.replace`) e `mask_secret()` |
| SEC-03 | Crítica | `app/engines/backup_engine.py` | `backup_engine.py:30,77,242` | Backup zip e restauração sem exclusão formal de segredos, sem snapshot SQLite consistente e com falha `PermissionError` no Windows sob pool ativo | Vazamento de `.env`/tokens no zip, risco de banco corrompido durante escrita e falha ao restaurar no Windows | `FORBIDDEN_SECRET_PATTERNS`, allowlist explícita, `_sqlite_online_snapshot()` via `Connection.backup()`, verificação SHA-256 + CRC + zip-slip, snapshot pré-restauração, fallback online em `PermissionError` e rollback em `OSError` |
| SEC-04 | Crítica | `app/api/routes.py` / `app/api/v21_routes.py` / `app/core/security.py` | `routes.py:278`, `v21_routes.py:128-132`, `security.py:421` | Streaming (`/api/audio/stream/{track_id}`) e análise local precisavam de validação canônica unificada contra traversal e symlinks | Leitura ou exposição potencial de arquivos fora do diretório autorizado de mídia | `validate_authorized_audio_path()` com resolução absoluta, bloqueio de `..`, symlinks fora da raiz, verificação de extensão/tipo e checagem de magic bytes (`validate_audio_magic_bytes`) |
| SEC-05 | Crítica | `app/core/security.py` | `security.py:150,246` | Verificação prévia de URL isolada não protegia contra DNS rebinding nem redirecionamentos HTTP para destinos internos | Requisições de busca, capas, letras ou downloads podiam ser redirecionadas para `127.0.0.1`/RFC1918/IPv6/metadata | Bloqueio completo IPv4/IPv6/CGNAT/loopback/link-local/obfuscated IPs + `SSRFSafeAsyncTransport` / `SSRFSafeSyncTransport` com pinagem DNS+IP e validação em cada hop |
| DB-01 | Alta | `app/core/database.py` | `database.py:20-85,345,383` | Migrações sem tabela de histórico/checksum, sem backup pré-migração, erro em URLs Windows (`sqlite:///C%3A...`), colunas legadas faltantes e conexões antigas sem `PRAGMA foreign_keys` | Falhas em bancos v2.0 no Windows e chaves estrangeiras não aplicadas em conexões reaproveitadas | `LATEST_SCHEMA_VERSION = 4`, `schema_migrations`, `_sqlite_db_path_from_engine()` usando `eng.url.database`, backup pré-migração, `validate_schema()`, `MigrationError`, `target_engine.dispose()` em `configure_sqlite_engine()` |
| ENG-01 | Alta | `app/engines/technical_analysis.py` | `technical_analysis.py:98-140` | `_resolve_ffmpeg_binary` falhava ao localizar pacotes `Gyan.FFmpeg` do WinGet com subdiretório `ffmpeg-*` no Windows e tratava `-inf` incorretamente como clipping `0.0` | Falha de análise técnica no Windows (baseline com 7 falhas / 9 erros) e falso positivo em áudio silencioso | Busca corrigida em WinGet `Links`/`Packages`, instalação FFmpeg 9.1 validada e tratamento explícito de `-inf`/`+inf` sem clipping falso |
| ENG-02 | Alta | `app/engines/loudness_engine.py` / `app/engines/audio_quality_intelligence.py` | `loudness_engine.py:24`, `audio_quality_intelligence.py:273,313,654` | Fallbacks numéricos sintéticos (`-16.0` LUFS / `100.0 EXCELLENT`) quando FFmpeg ou arquivo local estavam ausentes; falta de estado explícito por métrica | Ocultamento de falhas/indisponibilidade por valores fictícios | Removido fallback falso; estados formais `MEASURED`, `INFERRED`, `ESTIMATED`, `UNAVAILABLE`, `ANALYSIS_FAILED`, `SILENT_SIGNAL` e campo `metric_provenance` |
| ENG-03 | Alta | `app/core/matcher.py` / `app/engines/source_quality_comparator.py` / `app/engines/upgrade_engine.py` | `matcher.py:84,251,294`, `comparator.py:52,189`, `upgrade_engine.py:112` | Previews de 30s podiam ser separados de faixas completas; cortes espectrais `< 17.6 kHz` não propagavam `suspected_transcode`; `UpgradeEngine` pulava checagem de ISRC/versão se `local_path` fosse `None` | Falso agrupamento/substituição de versões distintas ou classificação indevida de upscales | Guardas de ISRC e versão executados antes do atalho de arquivo ausente, `_is_detected_upscale()` propagado para `suspected_transcode`, agrupamento de previews preservado |
| ENG-04 | Alta | `app/engines/download_studio.py` | `download_studio.py:35,67` | Ausência de estado `TAGGING` na tabela formal, ausência de vínculo criptográfico na aprovação comercial e risco de perda de arquivo em falha de substituição | Transições inválidas não bloqueadas e possível reutilização de aprovação se oferta comercial mudasse | `VALID_JOB_TRANSITIONS`, `InvalidStateTransitionError`, `compute_approval_fingerprint()`, backup pré-substituição e rollback automático |
| ENG-05 | Média | `app/providers/amazon.py` / `app/engines/exporter.py` / `app/engines/deduplicator.py` / `app/engines/ai_curator.py` | `amazon.py:26`, `exporter.py:9,14`, `deduplicator.py:88,165` | `AmazonMusicProvider` retornava catálogo mockado; exportador CSV/M3U aceitava fórmulas e CRLF; `Deduplicator` omitia metadados (`album`, etc.) e `AICurator` usava `id=None` | Dados simulados em produção, risco de CSV injection e perda de metadados ao mesclar duplicatas | `AmazonMusicProvider` retorna lista vazia quando indisponível; `_sanitize_csv_cell` + escape CRLF; preservação completa de metadados e `merge_track_group()`; filtro seguro em `AICurator` |
| API-01 | Média | `app/api/v22_routes.py` / `app/api/routes.py` | `routes.py:105-174`, `v22_routes.py:129-158` | Rotas de fonte desconhecida podiam falhar sem 404 uniforme, parâmetros sem limite de paginação e `retry` sem validação 409 | Erros HTTP inconsistentes e payloads sem teto | Respostas 404 explícitas, bounds via `Query(ge=..., le=...)`, 409 em transições inválidas e novos endpoints `/api/system/security`, `/api/auth/session`, `/api/admin/backups*` |
| FE-01 | Média | `frontend/src/audio/djAudioEngine.ts` / `client.ts` / `Sidebar.tsx` | `djAudioEngine.ts:25,79,456`, `client.ts:55,61`, `Sidebar.tsx:88` | Sem limiter master anti-clipping nem recuperação de `AudioContext`, 17 avisos `oxlint`, estado ausente `activeRecDeck` e cliente sem cabeçalho CSRF | Saturação de soma nos decks, travamento após suspensão do SO e rejeição de mutações autenticadas | `masterLimiter` (`DynamicsCompressorNode`), listener `statechange` + `resumeContext()`, `decodeRgbWaveform` abortável, `X-CSRF-Token`, badge `LOCAL_ONLY`/`LAN_EXPOSED`, 0 avisos `oxlint`/`tsc` |

---

## 3. Segurança

- **Política de acesso (`app/config.py`, `app/core/auth.py`, `main.py`):**
  - Bind padrão em `127.0.0.1` via `effective_bind_host()`. Exposição em rede exige `ALLOW_LAN=True` explícito (`exposure_mode()` retorna `"LOCAL_ONLY"` ou `"LAN_EXPOSED"`).
  - `DEBUG = False` por padrão em `Settings`.
  - Autenticação administrativa baseada em token de 256 bits (`secrets.token_urlsafe(32)`) em `.omniplaylist_admin_token` (permissão `0600` em POSIX) ou `ADMIN_TOKEN` via env, com CLI de recuperação (`python -m app.core.auth show-status` e `python -m app.core.auth rotate-token --reveal`).
  - Sessões web via cookie `omni_admin_session` assinado com HMAC-SHA256 (`HttpOnly`, `SameSite=Lax`, TTL 12h) combinadas a cookie não-HttpOnly `omni_csrf_token`, validação obrigatória de cabeçalho `X-CSRF-Token` e checagem estrita de `Origin`/`Referer` (`is_same_origin`).
  - Endpoints destrutivos, alteração de credenciais, busca/aquisição e backups protegidos por `Depends(require_admin)`; leitura em modo LAN protegida por `Depends(require_read_access)`; WebSocket `/api/ws/progress` protegido por `verify_websocket_access`.
- **Credenciais (`app/core/credentials.py`, `POST /api/sources/credentials`):**
  - Somente 16 chaves explícitas em `ALLOWED_ENV_CREDENTIAL_KEYS` são aceitas (campos extras rejeitados por `ConfigDict(extra="forbid")`).
  - Valores limitados a 512 caracteres; caracteres de controle (`\r`, `\n`, `\x00`) e aspas rejeitados (`CredentialValidationError` → HTTP 400).
  - Persistência em `.env` com lock exclusivo entre processos, gravação temporária + `os.fsync` + `os.replace`, `mask_secret()` garantindo que nenhuma resposta ou log exponha tokens/senhas em texto puro.
- **Backup e restauração (`app/engines/backup_engine.py`):**
  - Allowlist estrita de conteúdo (`omniplaylist.db`, `manifest.json`) e denylist `FORBIDDEN_SECRET_PATTERNS` bloqueando `.env`, `.omniplaylist_admin_token`, `*.pem`, `*.key`, `cookies.txt`, `amazon_cookies.json`, `ytmusic_auth.json`.
  - Snapshot SQLite consistente via API nativa de backup online (`src.backup(dst)`), funcionando mesmo sob transação WAL ativa (`BEGIN IMMEDIATE`).
  - Manifesto com SHA-256 e verificação pré-restauração (zip-slip, presença de segredos, CRC/hash, `PRAGMA integrity_check`), criação automática de snapshot pré-restauração e restauração atômica com fallback seguro no Windows quando o arquivo está bloqueado por handle e rollback automático em falha.
- **Streaming e leitura local (`GET /api/audio/stream/{track_id}`, `app/core/security.py`):**
  - `validate_authorized_audio_path()` resolve caminhos reais, bloqueia `..`, restringe aos diretórios em `authorized_media_dirs()` (`DOWNLOAD_DIR` + `ALLOWED_MEDIA_DIRS`), bloqueia symlinks que escapem da raiz autorizada e valida extensão/MIME e assinatura binária (`validate_audio_magic_bytes`).
- **Anti-SSRF (`app/core/security.py`):**
  - `validate_external_url` bloqueia literais privados, loopback (`127.0.0.0/8`, `::1`, `0x7f000001`, `2130706433`), link-local (`169.254.0.0/16`, `fe80::/10`), CGNAT (`100.64.0.0/10`), IPv4-mapped IPv6 (`::ffff:127.0.0.1`), hosts `.local`/`.internal`/`metadata.google.internal`, credenciais em URL (`user:pass@`) e esquemas não-HTTP(S).
  - `SSRFSafeAsyncTransport` / `SSRFSafeSyncTransport` executam resolução DNS, validações IP e pinagem de conexão no momento da requisição real, com `follow_redirects=False` e revalidação manual a cada hop de redirecionamento e limites de payload.
- **Cobertura de testes de segurança:** 23 casos em `tests/test_security_hardening.py` + 4 casos em `tests/test_backup_hardening.py` + 3 casos em `tests/test_v22_discovery_acquisition.py`, todos executados e aprovados.

---

## 4. Engines

### Resumo da validação por engine
- **`TrackMatcher` (`app/core/matcher.py`):** validado em `tests/test_matcher.py` (4/4) e matriz positiva/negativa em `tests/test_engines_validation.py` (`test_track_matcher_positive_and_negative_matrix`). Verifica acentuação, `feat.`/`ft.`, remixes, versões live/cover/acoustic/extended/radio edit/instrumental/explicit-clean, ISRC ausente vs divergente, duração divergente e agrupamento de prévias de 30s com gravações completas sem falsos positivos por título idêntico de artistas diferentes.
- **`SourceQualityComparator` (`app/engines/source_quality_comparator.py`):** validado em `test_source_quality_comparator_formats_transcodes_cutoffs_and_versions` e `test_comparator_ranks_verified_flac_above_mp3_320_above_suspected_transcode`. Diferencia evidência `MEASURED`, `DECLARED` e `INFERRED`; propaga corte brickwall `< 17.6 kHz` via `_is_detected_upscale()` para `suspected_transcode=True`, impedindo que container FLAC falsificado vença MP3 320 real ou prévias vençam fontes completas.
- **`UpgradeEngine` (`app/engines/upgrade_engine.py`):** validado em `tests/test_download_studio.py` (3/3) e `tests/test_engines_validation.py`. Guardas de identidade/ISRC/versão bloqueiam substituições incompatíveis (`DIFFERENT_VERSION`) antes mesmo do atalho de arquivo local ausente, bem como bloqueiam transcodificações/prévias; substituição em disco cria backup prévio e executa rollback em erro.
- **`AudioQualityIntelligenceEngine` (`app/engines/audio_quality_intelligence.py`):** validado em `tests/test_audio_quality_intelligence.py` (3/3) e `tests/test_engines_validation.py`. Classificação de origem e `compute_car_audio_score` retornam `car_audio_score=None` e `UNAVAILABLE` quando faltam arquivo e medições, expondo `metric_provenance` (`MEASURED`, `INFERRED`, `ESTIMATED`, `UNAVAILABLE`, `ANALYSIS_FAILED`) sem fabricar notas.
- **`LoudnessEngine` e `TechnicalAnalysisEngine` (`app/engines/loudness_engine.py`, `technical_analysis.py`):** validados em `tests/test_loudness_engine.py` (2/2), `tests/test_technical_analysis.py` (16/16) e `tests/test_engines_validation.py`. Testados com WAVs reais gerados via FFmpeg, MP3 transcodificado, silêncio (`SILENT_SIGNAL`), clipping e arquivos corrompidos (`ANALYSIS_FAILED`) além de tags ReplayGain ID3/Vorbis.
- **`DownloadStudioEngine` e `AcquisitionEngine` (`download_studio.py`, `acquisition_engine.py`):** validados em `tests/test_download_studio.py` (3/3), `tests/test_v22_discovery_acquisition.py` (8/8) e `tests/test_engines_validation.py`. Máquina de estados formal (`VALID_JOB_TRANSITIONS` incluindo `TAGGING`), `InvalidStateTransitionError`, `compute_approval_fingerprint()` impedindo reuso de aprovação quando oferta/custo/candidato muda, rejeição de payload HTML/magic-bytes inválidos e persistência de `AudioProvenance` e `AcquisitionRecord`.
- **`PlaylistExporter`, `Deduplicator`, `AICurator`, `DJIntelligenceEngine`, `MusicalAnalysisEngine`, `PlaylistManager`, `PlaylistHealthEngine`, `DeviceSync`, `MetadataEditor`, `SearchEngine`, `MusicDiscovery`:** validados por suas suítes dedicadas (`test_engines.py`, `test_musical_analysis.py`, `test_dj_technical_analyzer.py`, `test_playlist_manager_and_sequencer.py`, `test_playlist_health.py`, `test_smart_dj.py`, `test_device_sync.py`, `test_metadata_editor.py`, `test_search_engine.py`, `test_music_discovery.py`).

### Matriz de Provedores (Fase 5)

#### 14 Source Adapters registrados (`app/sources/registry.py` / `app/sources/adapters/`)
Verificados via contrato unitário em `tests/test_v22_provider_contracts.py` (8/8):

| ID | Categoria | Auth | Search / Metadata | Preview / Full Download | Licença & Restrições | Rate limit / Health check / Erros |
|---|---|---|---|---|---|---|
| `internet_archive` | `AUTHORIZED_DOWNLOAD` | Não | Track, Artist, Album | Sim / Sim (`archive.org`, FLAC/WAV/MP3/OGG) | CC / Domínio Público / Live Music Archive; derivativos MP3 marcados (`is_derivative=True`) | Suave (0,3s); health check via `metadata`; HTTP != 200 degrada |
| `wikimedia_commons` | `AUTHORIZED_DOWNLOAD` | Não | Track | Sim / Sim (OGG/FLAC/WAV/MP3) | CC0/CC-BY/Domínio Público por arquivo | User-Agent conforme política; HTTP erro controlado |
| `audius` | `AUTHORIZED_DOWNLOAD` | Não (`app_name`) | Track, Artist | Sim / Somente se `is_downloadable/downloadable=true` | Licença independente por faixa; não baixáveis ficam `NOT_DOWNLOADABLE` | API pública v1; falhas isoladas por `MusicSearchEngine` |
| `jamendo` | `AUTHORIZED_DOWNLOAD` | `JAMENDO_CLIENT_ID` | Track, Artist, Album | Sim / Somente se `audiodownload_allowed=true` | CC (uso pessoal) / Jamendo Licensing | Chave gratuita dev; sem chave reporta não configurado |
| `freesound` | `AUTHORIZED_DOWNLOAD` | `FREESOUND_API_KEY` (original via OAuth2) | Track | Sim (`preview-hq-mp3`) / Original exige OAuth2 | CC0 / CC-BY / CC-BY-NC | 60 req/min com `RateLimiter`; preview marcado como tal |
| `soundcloud` | `PREVIEW_STREAMING` | `SOUNDCLOUD_CLIENT_ID` | Track | Streaming/preview / Somente CC/free-download autorizado | Direitos autorais/CC conforme faixa | Chave necessária; `is_preview=True` por padrão |
| `itunes` | `PREVIEW_STREAMING` | Não | Track, Artist, Album | Prévia M4A/AAC 30s / Nunca download completo | Catálogo Apple | Rate limit HTTP; `downloadable=False` imposto |
| `deezer` | `PREVIEW_STREAMING` | Não | Track, Artist, Album | Prévia MP3 30s / Nunca download completo | Catálogo Deezer | Rate limit HTTP; `downloadable=False` imposto |
| `musicbrainz` | `DISCOVERY` | Não (User-Agent) | Recording / MBID / ISRC | Não / Nunca download completo | Metadados públicos | `RateLimiter` 1 req/s dentro de `_build_client()` |
| `discogs` | `DISCOVERY` | `DISCOGS_TOKEN` | Release / Track / Artist | Não / Nunca download completo | Metadados comerciais | Sem chave degrada graciosamente |
| `tidal` | `COMMERCIAL_DELIVERY` | `TIDAL_CLIENT_ID` + `SECRET` | Catálogo (stub contrato) | Não direto / Requer aprovação comercial + parceiro | Assinatura / Parceiro oficial | `requires_payment=True`, bloqueado sem credenciais/aprovação |
| `sevendigital` | `COMMERCIAL_DELIVERY` | `SEVENDIGITAL_API_KEY` + `SECRET` | Catálogo / Preview | Preview / Requer compra e aprovação explícita | Loja comercial 7digital | `approval_fingerprint` obrigatório; falhas HTTP tratadas |
| `rights_foundry` | `COMMERCIAL_DELIVERY` | `RIGHTS_FOUNDRY_API_KEY` | Catálogo licenciado | Requer licenciamento/aprovação comercial | Licenciamento comercial | Bloqueado sem chave e sem aprovação explícita |
| `qobuz` | `COMMERCIAL_DELIVERY` | `QOBUZ_APP_ID` + `USER_TOKEN` | Catálogo Hi-Res | Requer compra/parceria oficial Qobuz | Loja Hi-Res Qobuz | Sem API pública gratuita; bloqueado até aprovação |

#### 6 Legacy Providers de enriquecimento (`app/providers/`)
- **`MusicBrainzProvider` (`musicbrainz.py`):** sem chave, rate limiter 1 req/s, User-Agent explícito, lookup MBID/ISRC via `build_safe_async_client`.
- **`ITunesProvider` (`itunes.py`):** sem chave, capas HD 1400x1400 e prévias 30s, transporte seguro SSRF.
- **`DeezerProvider` (`deezer.py`):** sem chave, normalização testada em `tests/test_providers.py`, prévias 30s, nunca download completo.
- **`LastFMProvider` (`lastfm.py`):** requer `LASTFM_API_KEY`, busca tags/faixas similares, degrada retornando vazio sem chave.
- **`ListenBrainzProvider` (`listenbrainz.py`):** `LISTENBRAINZ_TOKEN` opcional, recomendações laboratoriais com transporte SSRF-safe.
- **`AcoustIDProvider` (`acoustid.py`):** requer `ACOUSTID_API_KEY` + binário `fpcalc`, reporta `missing_fpcalc` quando aplicável.
- **`AmazonMusicProvider` (`amazon.py`):** removido stub falso de faixas fictícias; `is_available=False` até implantação de fluxo oficial autenticado.

---

## 5. Banco

- **Versionamento e migrações (`app/core/database.py`):**
  - Tabela formal `schema_migrations` (`version`, `name`, `checksum`, `applied_at`) combinada com `PRAGMA user_version` (`LATEST_SCHEMA_VERSION = 4`).
  - Quatro etapas idempotentes em `MIGRATIONS`: `v1_technical_and_musical_columns`, `v2_quality_intelligence_and_playlists`, `v3_provenance_and_approval_binding` e `v4_indexes_and_integrity`.
  - `_sqlite_db_path_from_engine` usa `eng.url.database` diretamente para evitar falhas de URL-encoding de caminhos Windows (`C%3A...`).
  - Backup pré-migração consistente via `sqlite3.Connection.backup()` em `<db_dir>/backups/pre_migration/` antes de qualquer avanço de versão.
  - Exceções críticas geram rollback transacional, log estruturado e `MigrationError` (fail-loud).
- **Integridade referencial e concorrência:**
  - `configure_sqlite_engine` ativa `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = 15000`, `PRAGMA journal_mode = WAL` e `PRAGMA synchronous = NORMAL`, executando `target_engine.dispose()` para reciclar conexões antigas do pool.
  - `validate_schema()` executa `PRAGMA quick_check` e `PRAGMA foreign_key_check` pós-migração.
- **Avaliação sobre adoção do Alembic:** avaliado e **não adotado neste sprint** porque o projeto utiliza SQLite embarcado mono-arquivo gerenciado por `SQLModel.metadata.create_all()` + migrações aditivas controladas, e introduzir Alembic em runtime sobre bancos v2.0 existentes sem histórico de revisão exigiria stamping artificial ou recriação de tabelas. O mecanismo implementado (`schema_migrations` com checksum + snapshot pré-migração + `PRAGMA foreign_key_check`) atende aos critérios sem risco destrutivo.
- **Testes realizados:** `tests/test_database.py` (1/1), `tests/test_v21_migrations.py` (1/1), `tests/test_technical_analysis.py::TestDatabaseMigration` (1/1) e `tests/test_database_migrations_hardening.py` (3/3 cobrindo v2.0 completo, parcialmente migrado/idempotente e falha ruidosa em DB corrompido).

---

## 6. API

### Endpoints validados
- **Sistema & Autenticação (`app/api/routes.py`):**
  - `GET /api/system/security` (status de versão `2.2.0`, `exposure_mode`, `bind_host`, `allow_lan`, `debug`, `schema_version`, comando de recuperação).
  - `POST /api/auth/session` (troca token administrativo por cookies `omni_admin_session` + `omni_csrf_token`) e `POST /api/auth/logout`.
  - `GET /api/admin/backups`, `POST /api/admin/backups`, `POST /api/admin/backups/{backup_id}/verify`, `POST /api/admin/backups/{backup_id}/restore`.
  - `GET /api/audio/stream/{track_id}` (Range/streaming apenas dentro de `authorized_media_dirs()`).
  - `WS /api/ws/progress` (validação de origem e autorização em LAN).
- **v2.1 & v2.2 (`app/api/v21_routes.py`, `app/api/v22_routes.py`):**
  - `/api/sources`, `PATCH /api/sources/{provider_id}` (404 para provedor desconhecido), `POST /api/sources/{provider_id}/health-check` (404 para desconhecido), `POST /api/sources/credentials` (validação estrita + mascaramento).
  - `/api/discovery/search`, `/api/discovery/compare`, `/api/acquisition/auto`, `/api/acquisition/batch`, `/api/downloads/jobs/{job_id}/approve` (`expected_fingerprint`), `/api/downloads/jobs/{job_id}/retry` (HTTP 409 se estado não permitir retry).
  - Paginação e parâmetros limitados (`Query(ge=..., le=...)`) e tratamento explícito de 400/401/403/404/409/503.

### Mapeamento Arquitetura Ativa vs Legada (Fase 7) e Migração Incremental de Routers
- **Ativo em produção:**
  - Entrypoint `main.py` → inclui `app/api/routes.py` (`/api`), `app/api/v21_routes.py` (`/api`), `app/api/v22_routes.py` (`/api`), monta `/assets` a partir do build React/Vite `app/ui/dist/` e `/static` a partir de `app/ui/static/`.
  - Frontend ativo: `frontend/src/` (`App.tsx`, `client.ts`, `djAudioEngine.ts`, views React Studio Dark).
- **Código legado preservado:**
  - `app/ui/pages/*.py`, `app/ui/layout.py`, `app/ui/player.py`, `app/ui/theme*.py` (antigas páginas NiceGUI) e `app/ui/static/js/*.js` (`dj_audio_worklet.js`, `dj_realtime_engine.js`). Mantidos intencionalmente porque não interferem na SPA ativa e são verificados pelos testes existentes (`tests/test_api.py::test_all_ui_pages_render_successfully` e `tests/test_dj_mode_realtime.py`).
- **Plano de migração incremental de routers recomendado:**
  1. Extrair domínio de biblioteca/playlists/streaming de `app/api/routes.py` (>1.100 linhas) para módulos menores (`library_routes.py`, `playlists_routes.py`, `security_admin_routes.py`).
  2. Unificar os endpoints legados de provedores (`/api/providers/status` em `routes.py`) com `/api/sources` (`v22_routes.py`) mantendo aliases temporários de compatibilidade.
  3. Descontinuar `app/ui/pages/*.py` apenas após migrar `test_all_ui_pages_render_successfully` para testes E2E na SPA React.

---

## 7. Frontend

- **Qualidade de código & Build (`frontend/`):**
  - `oxlint`: **0 erros, 0 avisos** (corrigidos todos os 17 avisos prévios em `App.tsx`, `QualityDashboardView.tsx`, `ProvidersStatusView.tsx`, `PlaylistsStudioView.tsx`, `LibraryManagerView.tsx`, `SpectrumInspectorView.tsx` e `DjModeProView.tsx`).
  - `npx tsc -b --noEmit`: **0 erros de tipo** (incluindo restauração de estado `activeRecDeck` em `DjModeProView.tsx`).
  - `npm run build` (`vite build`): concluído com sucesso em **5,05s**, gerando bundle atualizado em `app/ui/dist/` (`index.html`, CSS e chunks JS/Essentia).
  - `npm audit --audit-level=high`: **0 vulnerabilidades encontradas**.
- **Web Audio DJ Mode Pro (`frontend/src/audio/djAudioEngine.ts`):**
  - Adicionado limiter brickwall master (`DynamicsCompressorNode`: threshold `-1 dBFS`, ratio `20:1`, knee `0`) protegendo contra clipping na soma dos decks A/B.
  - Adicionada monitoração `AudioContext.onstatechange` com `getHealth()`, `resumeContext()` e tentativa de recuperação automática após suspensão/interrupção.
  - Buffers de tempo e frequência master pré-alocados (sem alocação em loop de animação), reset de `peakHold` em `loadUrl()` e cancelamento (`AbortSignal`) em `decodeRgbWaveform`.
- **Segurança & UX (`frontend/src/api/client.ts`, `frontend/src/components/Sidebar.tsx`):**
  - `credentials: "same-origin"` e envio automático de `X-CSRF-Token` lido de `omni_csrf_token` em requisições mutáveis.
  - Sidebar exibe versão `STUDIO 2.2.0`, badge explícito de exposição (`LOCAL ONLY` / `LAN EXPOSED`), estado do esquema e painel local de bloqueio/desbloqueio administrativo preservando a identidade visual Studio Dark (`#0B0D12` / `#12161F` / `#1A202C`).

---

## 8. Testes

Resultados obtidos **após todas as alterações finais de código e formatação**:

| Teste | Resultado | Executado | Observações |
|---|---|---|---|
| `tests/test_api.py` | 4 passed (100%) | Sim | Endpoints base e renderização das páginas UI legadas |
| `tests/test_api_contracts.py` | 1 passed (100%) | Sim | Contratos de segurança, fontes (404), retry (409) e bounds de query |
| `tests/test_audio_quality.py` | 3 passed (100%) | Sim | Perfis de qualidade, arquivo ausente e scan da biblioteca |
| `tests/test_audio_quality_intelligence.py` | 3 passed (100%) | Sim | PCM/MP3/AAC, detecção de upscale vs acústico, clipping/silêncio/proveniência |
| `tests/test_backup_engine.py` | 1 passed (100%) | Sim | Ciclo básico de criação, verificação e restauração de backup |
| `tests/test_backup_hardening.py` | 4 passed (100%) | Sim | Exclusão de segredos, snapshot sob WAL ocupado, corrupção, rollback e auth |
| `tests/test_database.py` | 1 passed (100%) | Sim | Modelos SQLModel e relacionamentos |
| `tests/test_database_migrations_hardening.py` | 3 passed (100%) | Sim | Migração v2.0→v4 com backup prévio, idempotência parcial e erro em DB corrompido |
| `tests/test_device_sync.py` | 1 passed (100%) | Sim | Plano e execução de sincronização de dispositivos |
| `tests/test_dj_mode_realtime.py` | 5 passed (100%) | Sim | Assets WebAudio/Worklet, `/static/js/*`, matemática 6 bandas, `/dj-profile` |
| `tests/test_dj_technical_analyzer.py` | 2 passed (100%) | Sim | Análise de transição, EQ Assist, comparação A/B e fluxo integrado v2.1 |
| `tests/test_download_studio.py` | 3 passed (100%) | Sim | Decisões de upgrade, perfis/tagging/substituição atômica e rollback/cancelamento |
| `tests/test_engines.py` | 9 passed (100%) | Sim | Genre, Exporters (Playlist/Rekordbox/USB), AudioAnalyzer, AICurator, Deduplicator, Analytics, SmartLinks |
| `tests/test_engines_validation.py` | 5 passed (100%) | Sim | Matriz TrackMatcher, SourceQualityComparator, UpgradeEngine, Loudness states, CSV/Deduplicator/Amazon/Fingerprint |
| `tests/test_enrichment_and_dj_intelligence.py` | 5 passed (100%) | Sim | Rate-limiter MusicBrainz, cascata de fallback, degradação sem chaves, DJ/Camelot |
| `tests/test_loudness_engine.py` | 2 passed (100%) | Sim | Falha honesta sem fallback sintético + medição WAV real via FFmpeg |
| `tests/test_matcher.py` | 4 passed (100%) | Sim | ISRC exato, fuzzy match, faixas distintas e melhor candidato |
| `tests/test_metadata_editor.py` | 1 passed (100%) | Sim | Diff e aplicação de metadados |
| `tests/test_music_discovery.py` | 1 passed (100%) | Sim | Histórico e perfil de gosto musical |
| `tests/test_musical_analysis.py` | 5 passed (100%) | Sim | BPM/beatgrid/Camelot Am e C Major, arquivo curto/ausente, persistência em lote |
| `tests/test_omni_api_and_spa.py` | 3 passed (100%) | Sim | Busca/importação online, health/discovery/patch e serviço da SPA React compilada |
| `tests/test_playlist_health.py` | 2 passed (100%) | Sim | Auditoria de saúde de playlists e correção de caminhos |
| `tests/test_playlist_manager_and_sequencer.py` | 2 passed (100%) | Sim | CRUD, reordenação, export e sequenciamento inteligente |
| `tests/test_providers.py` | 2 passed (100%) | Sim | Normalização Deezer e persistência `.lrc` do LyricsEngine |
| `tests/test_search_engine.py` | 1 passed (100%) | Sim | Busca global multicritério |
| `tests/test_security_hardening.py` | 23 passed (100%) | Sim | Bind/LAN, cookies/CSRF, WebSocket origin, credenciais concorrentes, streaming traversal/symlink, 17 vetores SSRF + DNS rebinding/redirects |
| `tests/test_smart_dj.py` | 3 passed (100%) | Sim | Artistas únicos, exclusões e justificativas de transição |
| `tests/test_technical_analysis.py` | 16 passed (100%) | Sim | Probe WAV/MP3 reais, silêncio/clipping, persistência, parsing e integração LocalScanner |
| `tests/test_v21_migrations.py` | 1 passed (100%) | Sim | Migração idempotente sobre cópia de banco v2.0 |
| `tests/test_v22_discovery_acquisition.py` | 8 passed (100%) | Sim | SSRF, magic bytes HTML, separação de versões, ranking, cache/falha parcial, E2E aquisição e gating comercial |
| `tests/test_v22_provider_contracts.py` | 8 passed (100%) | Sim | Registro de 14 adaptadores, categorias estritas, regras CC/download e gating comercial |
| **Total Pytest (`.\.venv\Scripts\python.exe -m pytest -v`)** | **132 passed, 0 failed, 4 warnings (38.20s)** | **Sim** | Warnings externos apenas de `audioread`/`librosa` sobre deprecação Python 3.13 |
| Ruff (`ruff check --no-cache .`) | 0 erros (`All checks passed!`) | Sim | `line-length = 120`; `E501` ignorado apenas no legado `app/ui/**` |
| Python deps (`pip check`) | 0 incompatibilidades | Sim | `No broken requirements found.` |
| Secret scan (`git ls-files` + `git grep`) | 0 segredos rastreados | Sim | Sem `.env`, `.db`, tokens ou chaves hardcoded |
| Frontend (`oxlint` / `tsc -b` / `vite build` / `npm audit --audit-level=high`) | 0 erros, 0 avisos, 0 vulns | Sim | Build concluído em 5,05s gerando `app/ui/dist/` |
| Smoke test HTTP ao vivo (`127.0.0.1:18765`) | Aprovado | Sim | `/`, `/api/system/security`, `/api/sources`, `/api/sources/credentials` (401), `/api/auth/session`, `/api/admin/backups` |

---

## 9. Funcionalidades não verificadas

Em conformidade com a regra de não classificar validações externas ausentes como executadas ao vivo:

1. **Provedores externos comerciais e com chave de API** (`Spotify`, `Discogs`, `Last.fm`, `ListenBrainz`, `AcoustID/fpcalc`, `Jamendo`, `SoundCloud`, `Freesound`, `Tidal`, `7digital`, `The Rights Foundry`, `Qobuz`, `YouTube Music OAuth` e `Amazon Music`):
   - **Dependência:** credenciais reais do usuário no `.env` / arquivos de cookies e respostas em tempo real das APIs externas.
   - **Motivo da não execução ao vivo:** ambiente de validação sem chaves comerciais/pessoais configuradas para evitar acesso não autorizado ou vazamento.
   - **Resultado substituto:** validação de contratos HTTP, headers, flags de autorização, rate limits e tratamento de erros via `httpx.MockTransport` em `tests/test_v22_provider_contracts.py` e `tests/test_v22_discovery_acquisition.py`.
   - **Limitação:** mudanças futuras em payloads/endpoints remotos não cobertas pelo schema atual dos mocks só serão detectadas com chaves reais em rede aberta.
2. **Reprodução física de áudio e interações de browser no DJ Mode Pro (`djAudioEngine.ts` / `DjModeProView.tsx`):**
   - **Dependência:** placa de som física, saída de áudio do sistema operacional e sessão interativa em navegador Chromium/Firefox real.
   - **Motivo da não execução:** validação de sprint conduzida em pipeline CLI/unitária sem suíte Playwright com driver de áudio em browser real.
   - **Resultado substituto:** compilação TypeScript estrita (`tsc -b`), linting (`oxlint`), build Vite e testes de contrato da API `/dj-profile` e assets `/static/js/*`.
   - **Limitação:** audibilidade subjetiva de crossfade/EQ/pitch, comportamento de dispositivos Bluetooth/ASIO específicos e latência real de hardware permanecem dependentes de teste manual no navegador.
3. **Execução remota do workflow `.github/workflows/ci.yml` em runners GitHub Actions (`ubuntu-latest`):**
   - **Dependência:** push para repositório remoto no GitHub com Actions habilitado.
   - **Motivo:** execução apenas em repositório local nesta máquina Windows.
   - **Resultado substituto:** todos os comandos equivalentes do CI foram executados localmente (Ruff, Pytest completo, `pip check`, verificação de segredos Git, `oxlint`, `tsc`, `vite build`, `npm audit`).
   - **Limitação:** diferenças específicas de ambiente Linux (paths case-sensitive e instalação via `apt install ffmpeg`) só serão confirmadas na primeira execução remota no GitHub.

---

## 10. Arquivos alterados

Resumo de `git diff --name-status aa30549..a2e6d5c`: **138 arquivos no total** (**9 adicionados**, **129 modificados**), excluindo este relatório (`docs/OMNIPLAYLIST_22_HARDENING_REPORT.md`):

- **Adicionados (`A` — 9 arquivos):**
  - `.github/workflows/ci.yml`
  - `app/core/auth.py`
  - `app/core/credentials.py`
  - `tests/conftest.py`
  - `tests/test_api_contracts.py`
  - `tests/test_backup_hardening.py`
  - `tests/test_database_migrations_hardening.py`
  - `tests/test_engines_validation.py`
  - `tests/test_security_hardening.py`
- **Modificados (`M` — 129 arquivos):**
  - Configuração, raiz e docs (8 arquivos): `.env.example`, `.gitignore`, `README.md`, `iniciar.bat`, `main.py`, `pyproject.toml`, `app/__init__.py`, `app/config.py`.
  - API & Core (7 arquivos): `app/api/routes.py`, `app/api/v21_routes.py`, `app/api/v22_routes.py`, `app/core/database.py`, `app/core/matcher.py`, `app/core/models.py`, `app/core/security.py`.
  - Engines (`app/engines/`, 36 arquivos): `acquisition_engine.py`, `ai_curator.py`, `analytics_engine.py`, `audio_analyzer.py`, `audio_quality.py`, `audio_quality_intelligence.py`, `backup_engine.py`, `conversion_engine.py`, `deduplicator.py`, `device_sync.py`, `direct_importer.py`, `dj_exporter.py`, `dj_intelligence.py`, `download_studio.py`, `downloader.py`, `exporter.py`, `genre_engine.py`, `local_scanner.py`, `loudness_engine.py`, `lyrics_engine.py`, `metadata_editor.py`, `metadata_engine.py`, `metadata_enrichment.py`, `music_discovery.py`, `music_search_engine.py`, `musical_analysis.py`, `playlist_health.py`, `playlist_manager.py`, `scheduler_engine.py`, `search_engine.py`, `smart_links.py`, `source_quality_comparator.py`, `tagging_engine.py`, `technical_analysis.py`, `upgrade_engine.py`, `usb_exporter.py`.
  - Provedores & Fontes (`app/providers/` + `app/sources/`, 20 arquivos): `acoustid.py`, `amazon.py`, `base.py`, `deezer.py`, `itunes.py`, `lastfm.py`, `listenbrainz.py`, `musicbrainz.py`, `spotify.py`, `ytmusic.py`, `app/sources/base.py`, `app/sources/registry.py` e os 8 módulos em `app/sources/adapters/` (`audius.py`, `catalog_adapters.py`, `commercial_adapters.py`, `freesound.py`, `internet_archive.py`, `jamendo.py`, `soundcloud.py`, `wikimedia_commons.py`).
  - UI legada formatada (`app/ui/`, 20 arquivos): `layout.py`, `player.py`, `theme.py`, `theme_manager.py` e as 16 páginas em `app/ui/pages/`.
  - Frontend React (`frontend/`, 13 arquivos): `index.html`, `package.json`, `src/App.tsx`, `src/api/client.ts`, `src/audio/djAudioEngine.ts`, `src/components/Sidebar.tsx`, `src/types/music.ts` e as 6 views (`DjModeProView.tsx`, `LibraryManagerView.tsx`, `PlaylistsStudioView.tsx`, `ProvidersStatusView.tsx`, `QualityDashboardView.tsx`, `SpectrumInspectorView.tsx`).
  - Suítes de teste existentes atualizadas (`tests/`, 25 arquivos): `test_api.py`, `test_audio_quality.py`, `test_audio_quality_intelligence.py`, `test_backup_engine.py`, `test_database.py`, `test_device_sync.py`, `test_dj_mode_realtime.py`, `test_dj_technical_analyzer.py`, `test_download_studio.py`, `test_engines.py`, `test_enrichment_and_dj_intelligence.py`, `test_loudness_engine.py`, `test_metadata_editor.py`, `test_music_discovery.py`, `test_musical_analysis.py`, `test_omni_api_and_spa.py`, `test_playlist_health.py`, `test_playlist_manager_and_sequencer.py`, `test_providers.py`, `test_search_engine.py`, `test_smart_dj.py`, `test_technical_analysis.py`, `test_v21_migrations.py`, `test_v22_discovery_acquisition.py`, `test_v22_provider_contracts.py`.

---

## 11. Regressões

Durante o hardening foram detectadas e corrigidas (com regressão coberta por testes) as seguintes ocorrências:
1. **Remoção acidental de `import httpx` em `itunes.py` e `download_studio.py`:** causava `NameError` em `httpx.AsyncBaseTransport`; restaurado e coberto em `test_providers.py` e `test_download_studio.py`.
2. **Remoção acidental de estado `activeRecDeck` em `DjModeProView.tsx`:** causava erro TypeScript TS2304 no build; restaurado e validado com `tsc -b --noEmit`.
3. **Argumento duplicado `follow_redirects=False` em `download_studio.py`:** gerava `TypeError` ao chamar `build_safe_async_client`; corrigido e coberto pelos testes do DownloadStudio e AcquisitionEngine.
4. **Estado `"TAGGING"` ausente em `VALID_JOB_TRANSITIONS` (`download_studio.py`):** bloqueava a etapa de tagging com `InvalidStateTransitionError`; adicionado e validado em `test_download_studio.py`.
5. **Resolução DNS real dentro de `SSRFSafeAsyncTransport` durante testes offline `MockTransport`:** deixava `test_musicbrainz_rate_limiter_and_user_agent` sensível ao resolver local; `build_safe_async_client` agora desativa lookup DNS somente quando `transport` explícito é injetado (mantendo checagens literais de IP/host) e ativa pinagem DNS+IP em produção (`transport=None`).
6. **Colisão de `PermissionError` no Windows durante `POST /api/admin/backups/{id}/restore` e decodificação de caminhos URL-encoded em `eng.url.database`:** resolvidos com fallback de cópia online SQLite em `PermissionError` e leitura direta de `eng.url.database`, testados em `test_backup_hardening.py` e `test_database_migrations_hardening.py`.
7. **Patch obsoleto `tech_module.get_session` em `tests/test_technical_analysis.py`:** removido após limpeza do import não utilizado em `technical_analysis.py`, restabelecendo todos os 16 testes de análise técnica.

---

## 12. Segurança residual

1. **Armazenamento de credenciais em `.env` em texto puro no disco local:** adequado para aplicativo desktop single-user, porém não usa cofre criptografado do SO (Windows Credential Manager / DPAPI). Requer proteção de permissões da pasta do usuário.
2. **Transporte sem TLS em `ALLOW_LAN=True`:** a API FastAPI/Uvicorn serve HTTP plano; se o usuário habilitar `ALLOW_LAN=True` fora de rede doméstica confiável, cookies de sessão e cabeçalhos `X-Admin-Token` trafegarão sem TLS salvo uso de proxy reverso HTTPS.
3. **Ausência de rate-limiting/lockout em `/api/auth/session`:** adequado no padrão `LOCAL_ONLY`, mas em modo `LAN_EXPOSED` recomenda-se adicionar backoff após múltiplas tentativas inválidas de token.
4. **Execução externa do `yt-dlp` / `ffmpeg` como subprocessos:** argumentos são passados sem `shell=True` e caminhos/URLs passam por validação anti-SSRF/path-traversal, porém vulnerabilidades futuras nos binários externos continuam dependendo da atualização periódica de `ffmpeg` e `yt-dlp`.
5. **Módulos legados em `app/ui/`:** mantidos para compatibilidade de testes legados (e isentos da regra `E501` no Ruff); recomenda-se arquivamento/remoção gradual após cobrir a SPA React com testes Playwright E2E.

---

## 13. Git

- **Branch:** `main`
- **Commit inicial do sprint:** `aa30549` (`feat: release OmniPlaylist 2.2 (React Studio Dark UI, Audio Quality Intelligence, Playlist Studio, and Universal Multi-Source Discovery & Acquisition Engine)`)
- **Commits gerados no hardening:**
  1. `00866c1` — `security: harden access policy, admin auth, CSRF, credentials, backup and SSRF` (8 arquivos)
  2. `a68f0f4` — `fix(db): add versioned idempotent SQLite migrations, integrity checks and FK safety` (2 arquivos)
  3. `bff173c` — `fix(engines): harden matcher, quality comparator, upgrade rollback, loudness and source adapters` (56 arquivos)
  4. `fcda7b5` — `feat(api): enforce auth, safe audio streaming, backup endpoints and contract fixes` (5 arquivos)
  5. `ce7b68c` — `feat(frontend): harden DJ Web Audio limiter/recovery, CSRF client, exposure UI and lint` (13 arquivos)
  6. `a2e6d5c` — `test(ci): add hardening suites, Ruff formatting, CI workflow and version docs` (54 arquivos; nota: `app/core/models.py` e `app/engines/*` foram ajustados em commits separados conforme escopo)
  7. Commit final de documentação (`docs: add OmniPlaylist 2.2 hardening and validation report`) adicionando este relatório.
- **Higiene Git verificada:** nenhum arquivo `.env`, `*.db`, `.omniplaylist_admin_token`, `backups/`, `downloads/`, `exports/`, `app/ui/dist/` ou `.agents/` foi versionado; `omniplaylist.db` local do usuário permaneceu preservado.

---

## 14. Veredito final

**`APROVADO COM RESSALVAS`**

**Justificativa objetiva:** Todas as vulnerabilidades críticas de controle de acesso, credenciais, backups, streaming e SSRF foram corrigidas e comprovadas por 27 testes automatizados de segurança/backup mais 3 testes de migração em disco; a suíte completa de **132 testes**, Ruff (`0` erros), `pip check`, `oxlint`, `tsc -b`, `vite build`, `npm audit` e o **smoke test HTTP ao vivo** passaram após a última edição. As ressalvas aplicam-se exclusivamente às dependências externas não executáveis offline neste ambiente: integração ao vivo com APIs comerciais/autenticadas sem chaves reais configuradas (validadas apenas por contratos/mocks HTTP), audição/teste físico em navegador real com hardware de áudio no DJ Mode Pro e primeira execução remota da esteira GitHub Actions em runner Linux.

---

## 15. Próximos passos

1. Realizar push da branch `main` para o GitHub e acompanhar a primeira execução remota do workflow `.github/workflows/ci.yml` em `ubuntu-latest`.
2. Configurar chaves reais opcionais no `.env` (via interface Configurações / `POST /api/sources/credentials` autenticado) caso deseje executar smoke tests manuais ao vivo contra Discogs, Jamendo, Freesound, SoundCloud ou parceiros comerciais.
3. Executar uma sessão prática no navegador (`http://127.0.0.1:8000`) testando o DJ Mode Pro (Deck A/B, EQ, crossfade, hot cues e limiter) com saída de áudio real para validar latência e acústica no hardware alvo.
4. Planejar, em ciclo futuro, testes E2E Playwright contra a SPA React (`frontend/`) para permitir a aposentadoria definitiva dos módulos NiceGUI legados em `app/ui/pages/` e a subdivisão modular de `app/api/routes.py`.
