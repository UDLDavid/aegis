# FORK.md — cambios propios sobre syalia-srl/aegis

Este fork (`UDLDavid/aegis`) lleva los cambios de udl sobre `syalia-srl/aegis`.
La rama `udl/deploy` es la base de upstream más **todas** las ramas de cambio, y
lo que se instala en los servidores es una etiqueta suya: `udl-AAAA.MM.DD`.

- Remotos (en `~/proyectos/aegis`): `origin` = `UDLDavid/aegis` (este fork),
  `upstream` = `syalia-srl/aegis`.
- Base actual (desde 2026-12-31, `udl-2026.12.31`): `upstream/main` = `b6277ff9`
  (release 2.23.1), unida con un merge sobre la serie anterior (`3fe1ab31`).
  Etiqueta actual: `udl-2027.01.02.2`, la misma base más las series H e I.
  La versión de `pyproject.toml` es la de upstream: 2.23.1.
- PRs a upstream, todos abiertos y todos dentro de `udl/deploy`: #1114
  `pool-attribution`, #1115 `pool-connection`, #1136 `fix/message-delta-context`,
  #1214 `fix/cache-usage-from-result` (entró como `36f27430`), #1215
  `fix/price-agent-model`, #1225 `cascade-cross-harness`, #1249
  `issue-1244-session-lineage-env` (entró como el #2 del fork) y #1311
  `issue-1310-artifact-offline-state`.
- Solo del fork: la serie D (Command Code), la serie H (popup de los chips, #15
  del fork), este `FORK.md` y el método delfoss (`AGENTS.md`,
  `.claude/settings.json`, #10 y #11 del `main` del fork).
- Ramas todavía sin PR: `issue-1312-artifact-assets` y
  `issue-1312-artifact-videos` (serie I, las dos partes del #1312 de upstream).

### La unión con upstream 2.23.1 (2026-12-31)

Conflictos y cómo se resolvieron (`b29a7a6e`, `9c3821e4`):

- Cascada: upstream añadió SCOPE-2 (un fallo de cuota no sigue en otra cuota,
  `Step`, `same_quota`). Se aplica con el pool de la sesión (`_cooling_pool`),
  no con el harness, así que la caída por handoff a otro motor (serie E) sigue.
- Login: upstream quitó el token de aegis (`claude auth login` oficial). Se
  borró `claude/login.py`; la conexión conserva su comprobación de la clave y
  la sonda de `doctor` en `claude/probe.py`, y quita las variables OAuth de
  Claude por prefijo.
- Contexto: el contexto estimado de upstream más la guarda de la serie C.
- Cuota: los proveedores que sondean se refrescan al acabar el turno
  (upstream), filtrados por el pool de la sesión (serie A).
- Ayuda: los campos de conexión van en su sección «Another account».
- Tests de navegador que ya fallan en upstream puro en esta máquina:
  `test_tabs_reorder_per_browser_and_survive_a_reload`,
  `test_the_worker_forgets_the_views_of_closed_windows` y
  `test_a_long_press_on_a_tab_opens_the_sheet_and_a_card_keeps_its_menu`.

## Reglas de este fork

1. Un cambio = una rama = un PR. Si dos cambios dependen entre sí, se apilan
   (`pool-connection` va sobre `pool-attribution`).
2. El fragmento `changelog.d/<issue>-<slug>.<categoría>.md` va en la rama del
   PR, nunca en `udl/deploy`.
3. `udl/deploy` = punta de la serie + este `FORK.md`. No se edita para arreglar
   código: se regenera desde la rama de arriba y se vuelve a etiquetar.
4. La etiqueta de despliegue es anotada y apunta al commit exacto que debe
   correr en los dos servidores.
5. **No subir `version` de `pyproject.toml`** por encima de la de upstream. El
   enlace entre servidores compara versiones (`links.py`): los dos extremos
   deben correr el mismo build. El build real se identifica por el `commit_id`
   de `direct_url.json`.

## Los cambios

Cada fila es un commit de la serie; «prueba» es el selector de pytest que lo
cubre (además de `uv run pytest -q` completo y `uv run aegis doctor --probe`).

### A. El pool de una sesión — rama `pool-attribution`, PR #1114

Qué se rompe sin esto: la cuota se cobra al *harness* y no a la cuenta del
*pool*, así que un agente `go-claude` no descuenta de OpenCode Go y el enfriamiento
de modelos se comparte entre cuentas que no son la misma.

| commit | qué hace | prueba |
| --- | --- | --- |
| `bb40595d` | `pool_of` y `pool_of_record`: resolver el pool de una sesión | `tests/test_quota_gate.py` |
| `bd2f30fc` | el registro del spawn lleva el pool (opcional) | `tests/test_session.py` |
| `2881b4d7` | guards, avisos y líneas de schedule leen el pool de la sesión | `tests/test_guards.py tests/test_notices.py` |
| `a2296f69` | spec: diseño del pool de sesión, su revisión y el plan | — |
| `918e2557` | el enfriamiento se indexa por dueño y pool de la sesión | `tests/test_cascade.py tests/test_cascade_app.py` |
| `b6b5aa94` | el catálogo de modelos lee el enfriamiento por claves de agente | `tests/test_cascade.py` |
| `7acf7355` | el turno se factura a la cuenta del pool de la sesión | `tests/usage/test_turns.py` |
| `c3447983` | el pool resuelto aparece en la ficha de la sesión | `tests/test_quota_wire.py` |
| `220c496a` | el cliente dibuja el medidor del pool que nombra la ficha | `tests/test_pool_browser.py` |
| `3a51b02e` | una caída de pool se queda en su propio espacio | `tests/test_cascade.py tests/usage/test_turns.py` |
| `35d294e4` | formato de los tests de cascade | `tests/test_cascade.py tests/test_cascade_app.py` |
| `0d4b0fe2` | plan: A1–A3 hechos y sus desvíos | — |
| `b4b9fe61` | observe, refresco del turno y tarjeta de login se quedan en el pool de Claude | `tests/test_quota_wire.py tests/test_session.py` |
| `9685af4d` | el pool en la página de uso, fragmento de changelog y DESIGN | — |

### B. La conexión de un agente claude-code — rama `pool-connection`, PR #1115

Qué se rompe sin esto: no se puede declarar un agente claude-code con
`base_url`, `pool`, `api_key_file` o `env`; no existe `go-claude` y Claude Code
solo puede gastar la cuenta de Claude.

| commit | qué hace | prueba |
| --- | --- | --- |
| `5d4a23fc` | `agents`: parsear y rechazar una conexión (base_url, pool, api_key_file, env) | `tests/test_agent_config.py` |
| `8167f2d7` | Settings: la conexión se ve en la ficha y sobrevive a guardar | `tests/test_config_coverage.py tests/test_config_write.py` |
| `32312e5f` | el spawn lleva la conexión del agente y la guarda | `tests/test_agent_config.py tests/test_session.py` |
| `34cba04f` | `doctor`: informa de un agente de conexión sin el catálogo de Claude | `tests/test_doctor.py` |
| `e057d6c1` | los cuatro campos, nombrados, para que `env` no tome un `str` | — |
| `a80a42cf` | si el host cambia de harness, se sueltan conexión y pool | `tests/test_policy_spawn.py` |
| `a11d1024` | claude: la sesión corre contra su endpoint con su clave | `tests/fake_claude.py tests/test_btw.py` |
| `b3f65873` | un turno de conexión queda sin precio y su ficha sin dólares | `tests/test_meta.py tests/test_session.py` |
| `b01a7a4d` | `doctor --probe`: probar un agente de conexión | `tests/test_doctor.py` |
| `99bca06b` | docs: las cuatro claves, la sonda, fragmento de changelog y la excepción del login | — |
| `cdd14827` | el meta de una sesión viva se responde antes de que exista su fichero | `tests/test_session.py` |
| `4b9eca6d` | el transcript no pone dólares a un turno de conexión | `tests/test_fold.py` |
| `69a882fa` | el journal reconstruye el uso de una sesión desde su spawn | `tests/test_usage_e2e.py` |

### C. El contexto de una sesión con otro endpoint — rama `fix/message-delta-context`, PR #1136

Qué se rompe sin esto: con una conexión (OpenCode Go) todas las líneas
`assistant` traen `usage` a 0 y el contexto de la ficha se queda en 0; el uso
real solo viene en el `message_delta` de cada llamada. Va aparte de A y B: sale
de `origin/main` y se aplica encima de ellas con `cherry-pick`.

| commit | qué hace | prueba |
| --- | --- | --- |
| `cfd027b4` | el contexto sale del `message_delta`; una línea `assistant` a 0 no lo borra; respaldo con `get_context_usage` (`summary`) | `tests/test_claude_partial.py tests/test_session.py tests/test_control.py` |

### D. La ventana mensual de Command Code — rama `feat/commandcode-month`

Qué se rompe sin esto: `/alpha/billing/credits` publica lo que queda del bono
mensual pero no su tamaño, así que el medidor solo dibujaba las ventanas de
5 horas y semanal y el gasto del mes quedaba invisible. Va sobre la serie de
cuota de Command Code (`44e12fa9`) y la de la caché (`36f27430`).

| commit | qué hace | prueba |
| --- | --- | --- |
| `e6121a85` | lee `/alpha/billing/subscriptions`, mapea el plan a su bolsa y añade la barra `monthly` | `tests/test_quota_commandcode.py` |

### E. Cascada entre motores — rama `cascade-cross-harness`, PR #1225

Qué se rompe sin esto: una cascada `models:` no sale del motor del agente, así
que un agente no puede empezar en la cuenta de Claude y caer a Command Code u
OpenCode Go cuando Claude se agota. Con esto, una entrada `- agent: X` presta el
motor de X (harness, modelos, conexión y pool) y la sesión cae con un handoff a
una sesión nueva en ese motor. Va apilada sobre `pool-connection` (#1115) y trae
`main` de upstream hasta `e330c4c8`; se une a `udl/deploy` con un merge
(`udl-2026.12.09`). Conflictos de esa unión: `quota/__init__.py` (Command Code y
Codex en `PROVIDERS`), `quota_gate.py` (docstring) y `session.py` (la consulta
de contexto de la serie C junto al cierre de turno con bloqueos de ficheros), y
el test de claves de inferencia, que ahora incluye `codex`. Prueba:
`tests/test_cascade*.py tests/test_quota_*.py`. Fallos conocidos de esta
máquina: los tests de navegador (sin Chromium) y
`test_config_ops.py::test_doctor_detect_and_propose` (detecta los harnesses web
instalados).

### F. Artefactos sin conexión — rama `issue-1310-artifact-offline-state`, PR #1311

El estado que una página escribe sin conexión se guarda y se envía al volver.
Merge limpio.

### G. Precio de un modelo de conexión — rama `fix/price-agent-model`, PR #1215

`Ranking.score_for` lee un id sin prefijo bajo el proveedor de la conexión.
Conflicto con la reescritura de `ranking.py` de upstream: se portó encima.

### H. Popup de los chips del compositor — rama `issue-13-popup-chips`, PR #15 del fork

Qué se rompe sin esto: tocar el chip de modelo, esfuerzo o permiso borra el
texto que se estaba escribiendo. Con esto, cada chip abre un popup y solo `full`
pide confirmación. Entró con un merge del `main` del fork (`4bff195a`).
Conflictos de esa unión: `DESIGN.md`, `session.py`, `fake_claude.py` y
`test_lineage_env.py`, todos por el #2 del fork, que `udl/deploy` ya llevaba
adaptado; se conservó el lado de `udl/deploy`. Prueba:
`tests/test_chip_popup_browser.py tests/test_browser.py`.

Fallos de esta máquina en `udl-2027.01.01` que también da `udl-2026.12.31`:
`test_artifact_buffers`, `test_artifact_ranges` (Node lee los módulos del cliente
como CommonJS), `test_a_long_press_on_a_tab_opens_the_sheet_and_a_card_keeps_its_menu`
y, con la CPU cargada,
`test_a_sessions_patch_redraws_only_its_own_tab_and_card`.

### I. Artefactos sin conexión, con vídeos — ramas `issue-1312-artifact-assets` y `issue-1312-artifact-videos`

Qué se rompe sin esto: sin conexión no se puede abrir una página Markdown, las
respuestas sin enviar viven en la pestaña (`sessionStorage`) y se pierden al
cerrar la app, y un Send que no llegó al agente responde «enviado» al repetirlo
sin entregar nada. Es la primera parte del #1312 (la segunda, los vídeos, está
más abajo). Sale de `f72b2e40` (el #1310, la serie F) y entra con un
merge, sin conflictos de texto. `session.py` y `transcript/entries.py` cambian en
los dos lados: `send_failed` solo se registra en un envío con nonce de canvas,
así que el «continue» de la cascada (`_fall`) no lo toca.

| commit | qué hace | prueba |
| --- | --- | --- |
| `5445c32b` | spec: assets de artefacto que se reproducen sin conexión | — |
| `785a4622` | spec: las preguntas del revisor, resueltas | — |
| `759ff9ee` | plan de la primera parte | — |
| `2f0f0e41` | páginas y respuestas sin enviar se guardan en el dispositivo | `tests/test_artifact_offline_open_browser.py` |
| `f8e9c0d2` | la cola sale de la pestaña y pasa a `markdown-queue.js` | `tests/test_artifact_*_browser.py tests/test_markdown_conflicts_browser.py` |
| `6847c96f` | pregunta antes de pisar otro dispositivo y soporta una respuesta de guardado perdida | `tests/test_artifact_offline_open_browser.py tests/test_artifact_revisions.py` |
| `7d9a1940` | plan: dónde la cola se aparta de la spec | — |
| `a2dd406a` | abrir una página desde el dispositivo sin conexión | `tests/test_artifact_offline_open_browser.py` |
| `9d0cd1cf` | las respuestas en espera salen cuando el servidor responde, desde cualquier pantalla | `tests/test_artifact_offline_open_browser.py` |
| `29ffe221` | pregunta antes de enviar una página que cambió; sin bucles ni duplicados | `tests/test_artifact_offline_open_browser.py tests/test_artifact_revisions.py` |
| `85258efa` | ofrece las respuestas que una página cerrada no pudo recibir | `tests/test_artifact_offline_open_browser.py tests/test_artifact_revisions.py` |
| `33ac9dde` | docs: páginas que abren sin conexión | — |
| `0d375840` | test: retener todas las lecturas en la prueba de lectura parada | `tests/test_artifact_offline_open_browser.py` |
| `8ddd69f1` | contesta un Send que llegó antes de archivar su sesión | `tests/test_artifact_revisions.py` |
| `42e3b9b8` | las respuestas enviadas como mensaje llegan una vez y ninguna se pierde | `tests/test_artifact_offline_open_browser.py` |
| `d9cc2981` | test: tras un Send que llegó, leer solo la respuesta en cola | `tests/test_artifact_offline_open_browser.py` |
| `4ff75d1f` | una entrega de canvas fallida no cuenta como recibida | `tests/test_artifact_revisions.py` |
| `8175a9f3` | sin Web Locks, leer la fila antes de que una cola envíe | `tests/test_artifact_offline_open_browser.py` |
| `e6248a3b` | docs: las reglas de la entrega fallida y de no tener Web Locks | — |

#### Segunda parte: vídeos, audio e imágenes — rama `issue-1312-artifact-videos`

Qué se rompe sin esto: una página Markdown no puede llevar ficheros, y sin
conexión no hay vídeos que ver mientras se responde. El agente los deja en
`assets/` y los nombra con `data-asset`; el dispositivo los descarga solo y los
borra cuando ya no hacen falta, sin tocar nunca una respuesta. Sale de
`e6248a3b` (el final de la primera parte) y entra con un merge, sin conflictos.
Plan y desviaciones: `docs/superpowers/plans/2027-01-01-artifact-videos.md`.

Volver atrás cuesta: la base IndexedDB del navegador pasa de la versión 3 a la 4
(almacenes `mdclips` y `mdmedia`). Un build anterior no puede abrirla
(`VersionError`), así que en cada dispositivo que ya cargó este build se queda
sin copia local, y los mensajes y respuestas sin enviar quedan ocultos hasta
volver a un build con la versión 4. Antes de volver atrás, que cada dispositivo
haya enviado lo suyo. En el servidor, la tabla `assets` de cada página se añade
sin tocar las demás; un build anterior no borra los ficheros ya copiados.

| commit | qué hace | prueba |
| --- | --- | --- |
| `61462b42` | plan de la segunda parte | — |
| `4f2f1a4c` | el agente publica vídeo, audio e imágenes con la página | `tests/test_artifact_assets.py` |
| `27463a2e` | borra los ficheros de la página al cerrarla o archivar la sesión | `tests/test_artifact_assets.py` |
| `4232d504` | el dispositivo guarda los clips | `tests/test_artifact_media_browser.py` |
| `f99d9299` | la página los reproduce desde el dispositivo | `tests/test_artifact_media_browser.py` |
| `2cd4f8d5` | las descargas se reanudan; con enlace lento las respuestas van primero | `tests/test_artifact_media_browser.py` |
| `e9162463` | lista cada fichero con el tamaño de su copia | `tests/test_artifact_assets.py` |
| `1d712198` | comparar versiones conserva lo que tenga un elemento multimedia sin cerrar | `tests/test_artifact_assets.py` |
| `f9022953` | borra los ficheros de un borrador también tras un reinicio | `tests/test_artifact_assets.py` |
| `ae6d2cca` | no deja quitar un clip que el script aún nombra | `tests/test_artifact_assets.py` |
| `5c308048` | abandona un clip que llega dañado una y otra vez | `tests/test_artifact_media_browser.py` |
| `c5f7fe57` | estilo: tipos para `ty` | `tests/test_artifact_assets.py` |
| `25117adb` | corta la descarga que una versión nueva ya no pide | `tests/test_artifact_media_browser.py` |
| `b602e78b` | en un dispositivo lleno, los clips ceden sitio a las respuestas | `tests/test_artifact_media_browser.py` |
| `37e30963` | pide el fichero nuevo si un script renombra el elemento | `tests/test_artifact_media_browser.py` |
| `265d105b` | conserva los clips que una versión nueva o aún en pantalla necesita | `tests/test_artifact_media_browser.py` |
| `7bf7018b` | vuelve a probar el dispositivo al abrir la página | `tests/test_artifact_media_browser.py` |
| `1d3a6d93` | estilo: formato de los tests | `tests/test_artifact_media_browser.py` |
| `a19fdd0e` | una página sin clips no dibuja la línea de medios | `tests/test_artifact_media_browser.py` |
| `c09e16a7` | borra los clips cuando ya no hacen falta | `tests/test_artifact_media_browser.py` |
| `6ba5632a` | docs: vídeos dentro de una página | — |
| `11a45d0d` | revisión: sin conexión no borra clips; usar la página cuenta; cierres no vistos | `tests/test_artifact_media_browser.py` |

## Desplegar

```bash
# 1. En el repo: etiquetar (solo si cambió la serie)
git switch udl/deploy && git merge --ff-only udl/deploy-next   # pool-connection + serie C
git tag -a udl-2026.11.23 -m "build desplegado en udl-HP-Laptop-14-fq1xxx y vps"
git push fork udl/deploy && git push fork udl-2026.11.23

# 2. En cada extremo, el mismo ref
uv tool install --force "aegis-harness @ git+ssh://git@github.com/UDLDavid/aegis.git@udl-2026.11.23"

# 3. Comprobar que los dos tienen el mismo commit
python3 - <<'PY'
import glob, json
for p in glob.glob('/home/udl/.local/share/uv/tools/aegis-harness/lib/python*/site-packages/aegis_harness-*.dist-info/direct_url.json'):
    print(json.load(open(p)).get('vcs_info', {}).get('commit_id'))
PY

# 4. Reiniciar solo cuando los dos coinciden, en la misma ventana
ssh vps 'sudo systemctl restart aegis && systemctl is-active aegis'
# portátil: Ctrl-C en la terminal donde corre aegis y relanzar `aegis serve --detach`
```

Un `uv tool upgrade aegis-harness` sin referencia instala la **2.22.0 de PyPI** y
rompe el enlace: siempre por etiqueta.

## Actualizar cuando salga una versión

```bash
git fetch origin --tags && git fetch fork
git log --oneline a2c8d5ed..origin/main          # qué trae upstream
gh pr view 1114 -R syalia-srl/aegis --json state,mergedAt
gh pr view 1115 -R syalia-srl/aegis --json state,mergedAt
git cherry -v origin/main pool-connection        # "-" = ya está en upstream
# (un squash no se detecta con git cherry: míralo en el PR)

git switch pool-attribution && git rebase origin/main
git switch pool-connection && git rebase --update-refs origin/main
# si el #1114 ya entró:
git rebase --onto origin/main pool-attribution pool-connection

git range-diff a2c8d5ed..69a882fa origin/main..pool-connection
uv run pytest -q
# regenerar udl/deploy, nueva etiqueta y desplegar como arriba
```

Conflictos esperables: `src/aegis/session.py`, `app.py`, `config.py`,
`quota/*`, `cascade.py`, `claude/connection.py`, `client/js/*` y `help/*.md`.
`changelog.d/` casi nunca: cada fragmento es un fichero nuevo.

## Config y conocimiento

- Un solo `.aegis.yaml` en git con `hosts:` indexado por **nombre de servidor**
  (`udl-HP-Laptop-14-fq1xxx`, `vps`), desplegado con `cp` (un symlink se rompe
  al guardar desde Settings). `go-claude` va en la parte común.
- El conocimiento (skills y memorias) **no** se sincroniza: queda por servidor.
  Si algún día se comparte, repo privado y un `pull --allow-unrelated-histories`
  una sola vez. No publicar lo que lleve credenciales.
- `aegis link` federa sesiones, agentes, colas y schedules; no sincroniza
  configuración, conocimiento ni versiones. El enlace exige el mismo protocolo:
  si un extremo queda en otro build, pasa a `mismatch`/`too_old` hasta igualarlo.
