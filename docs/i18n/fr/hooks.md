# Événements de hook

<!-- i18n-source: docs/hooks.md @ d72a533a -->

> Cette page est une traduction de la page anglaise ; si les deux ne disent pas la même chose, c'est la version anglaise qui fait foi. ([English](../../hooks.md))

Claude Code lance des commandes de hook à des moments précis d'une tâche : un message est envoyé, un outil va s'exécuter, un outil a fini, la tâche est terminée, et ainsi de suite. aipager s'accroche à chacun de ces moments et en fait de l'activité dans Telegram : la carte d'activité, les demandes d'autorisation, les réponses, les notifications et le journal d'audit.

## <a id="how-it-is-wired"></a>Comment c'est branché

`aipager config` (ou `aipager setup`) ajoute les entrées d'aipager dans `~/.claude/settings.json` (ou `$CLAUDE_CONFIG_DIR/settings.json`, le fichier que lisent les sessions du daemon), et aipager les vérifie à chaque démarrage :

- une commande `aipager-hook` pour chacun des 16 événements ci-dessous, avec le filtre `*` sur les événements d'outil (`PreToolUse`, `PostToolUse`, `PermissionRequest`) ;
- un délai de 5 secondes sur `PreModelSwitch` et, depuis `aipager config` et `aipager setup`, un délai de 30 secondes sur `PermissionRequest` (le hook lui-même attend au plus 20 secondes, voir plus bas) ; les autres entrées utilisent la valeur par défaut de Claude Code ;
- la commande `statusLine`, `aipager-statusline`.

`aipager uninstall` retire de nouveau ces entrées (voir [commandes](commands.md#command-line-aipager-uninstall)).

Claude Code lance un nouveau processus `aipager-hook` (`aipager.dtach.notify_hook:main`) pour chaque événement. Il lit le JSON de l'événement sur stdin, ajoute deux champs (ci-dessous) et l'envoie à aipager en un seul datagramme sur un socket Unix. Le socket est, dans cet ordre : `$AIPAGER_INSTANCE_DIR/aipager.sock` pour une instance de test isolée, `$AIPAGER_SOCKET_PATH`, `$XDG_RUNTIME_DIR/aipager.sock`, ou `/tmp/aipager.sock`. Si aucun aipager n'écoute, l'événement est perdu, et le moniteur des sessions rattrape le retard grâce aux fichiers de la session. L'envoi n'attend que quand aipager a une longue file d'événements pas encore lus (sous Linux).

Un événement trop gros pour un seul datagramme (plus de 240 Kio, ou plus que la limite du système lui-même : environ 208 Kio sous Linux et 2 Kio par défaut sous macOS) passe plutôt par un fichier. Le hook l'écrit, accessible à son seul utilisateur, dans le dossier `aipager-spill-<uid>` à côté du socket, et envoie un court datagramme qui nomme le fichier ; aipager le lit et le supprime aussitôt, et traite l'événement comme s'il était arrivé entier, dans le même ordre. Les événements de plus de 4 Mio sont toujours perdus. Voir [sécurité](security.md) pour les vérifications sur ce dossier.

La plupart des événements coûtent à Claude Code environ 20 à 25 ms de démarrage de processus. Quelques-uns chargent aussi le code des règles d'aipager : avant un appel d'outil (la vérification de sécurité, voir [PreToolUse](#pretooluse)) environ 70 ms, à la fin d'une tâche (pour effacer la marque de tâche ouverte) environ 55 ms, et `UserPromptSubmit` (qui écrit les règles de la tâche). Un `PermissionRequest` attend exprès votre appui, jusqu'à 20 secondes, et un appel d'outil attend pendant qu'aipager tape un message dans sa session (5 secondes au plus, voir [PreToolUse](#pretooluse)).

Le hook limite sa propre mémoire à 1 Go. Un hook qui atteint la limite se termine avec une erreur (pour `PreToolUse`, le code de sortie que Claude Code lit comme un refus) et envoie à aipager un datagramme `hook_memory_cap_hit`, qui devient une notification dans la discussion, avec un bouton « 🐞 Signaler ceci » pour le propriétaire de l'installation (voir [rapports de problèmes](problem-reports.md)). Mettez `AIPAGER_DEBUG=1` dans l'environnement de la session pour que le hook et la ligne d'état affichent leurs diagnostics sur stderr.

## <a id="what-the-daemon-receives"></a>Ce qu'aipager reçoit

Le datagramme est le JSON de hook de Claude Code lui-même, avec les champs d'aipager en plus (quelques événements en portent d'autres, nommés sous chaque événement plus bas) :

| Champ | Sens |
|---|---|
| `hook_event_name` | L'événement (champ de Claude Code ; aipager répartit le travail selon lui). |
| `session_id`, `transcript_path`, `cwd`, ... | Les champs de Claude Code lui-même, tels quels. `session_id` est l'identifiant de conversation de Claude Code. |
| `session` | Ajouté par aipager : son nom pour la session, `claude-<name>`, tiré de la variable `CLAUDE_DTACH_SESSION` qu'aipager définit quand il lance une session. Les événements d'une session Claude Code qu'aipager n'a pas lancée n'ont pas de nom et aipager les ignore, sans toucher non plus à ses appels d'outil (voir [PreToolUse](#pretooluse)). |
| `sl_tokens` | Ajouté par aipager, sur chaque événement sauf `MessageDisplay`, quand le fichier de ligne d'état de la session existe : `context_pct`, `total_output`, `total_input`, `current_output`, `lines_added` et `lines_removed`. |
| `claude_pid` | Ajouté par aipager sur les événements de la session elle-même : le PID de son `claude` (le `CLAUDE_PID` de Claude Code), qui permet à aipager de retrouver ce claude dans la liste des sessions de Claude Code. |
| `bg_job` | Ajouté par aipager sur chaque événement d'une tâche d'arrière-plan de Claude Code qui compte pour la session (voir plus bas) : l'identifiant de la tâche. |

Les événements d'outil portent aussi `tool_name` et `tool_input`. Chaque événement déclenché à l'intérieur d'un sous-agent porte `agent_id` (et les événements de sous-agent, `agent_type`) ; ceux de la boucle principale n'en ont pas, et aipager s'en sert pour mettre les appels d'outil d'un agent sur la ligne de cet agent.

Les tâches d'arrière-plan de Claude Code exécutent elles aussi leurs hooks. ← sur une saisie vide fait passer la conversation d'une session dans une tâche d'arrière-plan (la vue des agents de Claude Code), et Claude Code garde aussi des processus d'arrière-plan de réserve prêts pour la tâche suivante. Leurs hooks tournent avec `CLAUDE_JOB_DIR` défini et héritent du nom de session du claude, quel qu'il soit, qui a lancé le service d'arrière-plan de Claude Code : ce nom ne dit rien sur eux. Le hook ne compte donc une tâche d'arrière-plan que pour la session dont le propre claude a fait passer sa conversation dans cette tâche : il trouve cette session dans le fichier de liaison de la tâche (`claude-bgjob-<job>.json`, qu'aipager écrit quand il voit le passage, voir [architecture](architecture.md#file-and-socket-layout)), ou sinon dans la liste des sessions de Claude Code, avec la table des PID d'aipager. Les événements d'une telle tâche arrivent à aipager comme ceux de cette session, avec `bg_job` défini, si bien que sa réponse, sa carte et ses demandes arrivent dans la discussion de la session. Tout autre processus d'arrière-plan est étranger : son hook n'écrit rien, n'envoie rien et n'affiche rien, sauf que `PreToolUse` vérifie toujours ses appels d'outil selon les règles de la session dont il a hérité et affiche un refus (il n'autorise jamais plus que cette session ne le ferait). Un processus d'arrière-plan d'une session qu'aipager n'a pas lancée est laissé tranquille, comme cette session. aipager ignore un événement `bg_job` qu'il ne peut rattacher à aucune session à l'arrière-plan, et ne crée rien pour lui.

## <a id="event-reference"></a>Référence des événements

Les gestionnaires d'aipager sont dans `aipager/dtach/hook_receiver.py` ; le travail propre du hook est dans `aipager/dtach/notify_hook.py`.

### <a id="sessionstart"></a>`SessionStart`

Une session a démarré, a repris ou a été compactée. Une session qu'aipager ne suit pas encore est enregistrée. Après un compactage, la carte affiche `📦 name · Conversation compactée (elle était à 82%)` (voir [PreCompact](#precompact--postcompact)). Pour une nouvelle conversation, le hook efface aussi la marque de tâche ouverte de la tâche précédente. Le premier `SessionStart` d'une tâche d'arrière-plan (source `fork`) ne fait que donner à aipager l'identifiant de conversation de la tâche ; il ne ferme pas la tâche en cours qui est passée avec elle. Le premier `SessionStart` d'une session ramenée de l'arrière-plan de Claude Code envoie les messages retenus entre-temps.

### <a id="sessionend"></a>`SessionEnd`

La session est terminée. Elle est marquée GONE : elle quitte la barre d'état épinglée et passe dans les sessions terminées, d'où `/resume` peut la ramener. `aipager session <name>` ou `/new <name>` en lance une nouvelle. Le `SessionEnd` d'une tâche d'arrière-plan (la tâche a été arrêtée) ne termine jamais la session : il termine une tâche que celle-ci a laissée ouverte, comme le fait `StopFailure`.

### <a id="userpromptsubmit"></a>`UserPromptSubmit`

Claude a pris un message, tapé dans le terminal ou envoyé depuis Telegram.

Le hook rapproche d'abord le message des notes d'autorisation de la session (`/tmp/claude-notes-<session>/`, une par message Telegram qu'aipager a tapé) et écrit les règles de la tâche dans `/tmp/claude-policy-<session>.json`, que lit la vérification [PreToolUse](#pretooluse) (voir [sécurité → comment les règles s'appliquent en équipe](security.md#team-mode-enforcement)). Il dit à aipager quels messages Claude a pris (un datagramme `queue_pickup`) avant de transmettre l'événement. Il fournit ensuite à Claude du contexte en plus quand il y en a : le style de réponse choisi dans `/settings` et, pour une réponse à un message plus ancien, ce que disait ce message et quand. Un message `<task-notification>` (Claude qui se réveille tout seul quand un agent ou une commande en arrière-plan finit) est la suite du même travail : il ne correspond à aucune note et garde les règles de la tâche.

aipager marque la session au travail, ouvre la carte d'activité s'il n'y en a pas (un message envoyé depuis Telegram en a déjà une), et change le 👀 des messages que Claude a pris en 👍. Un message envoyé pendant qu'une tâche tourne reçoit son 👍 quand Claude l'intègre à cette tâche ou commence la tâche suivante avec lui.

### <a id="pretooluse"></a>`PreToolUse`

Un outil va s'exécuter. C'est là que tourne la vérification de sécurité d'aipager, dans le hook, avant que Claude Code regarde ses propres règles d'autorisation :

- Une tâche lancée depuis Telegram est tenue par les règles du rôle de la personne qui l'a envoyée et par le socle de sécurité (chemins protégés, motifs de commandes), dont seul le rôle `owner` est exempté ; une tâche qu'aipager ne peut attribuer à personne reçoit le socle ; un message que vous avez tapé dans le terminal n'est pas limité. Les règles sont dans [groupes](groups.md#how-rules-work) et [sécurité](security.md#team-mode-enforcement).
- Quand une règle refuse l'appel, le hook affiche une décision `deny`, Claude Code refuse l'outil sans demander, et aipager est prévenu (`safety_blocked`) : la tâche s'arrête avec `🛑 x1 · Bloqué par une règle de sécurité : ... (arrêtée)`, et chaque appel d'outil suivant de cette tâche est refusé aussi.
- Un appel à `SendUserFile` (Claude envoie des fichiers dans le chat) est vérifié pour chaque tâche d'une session lancée par aipager, celle du propriétaire et un message tapé dans le terminal compris : le plancher d'envoi, les vérifications de fichier et les règles de la tâche ([sécurité](security.md#files-claude-sends)). Un appel refusé reçoit un `deny` sans la marque « aipager safety policy » : Claude lit pourquoi et vous le dit, la tâche continue, et le hook envoie à aipager `send_files_refused`, avec chaque fichier, pour le journal d'audit.
- Une vérification qui échoue refuse, sauf si les règles de la session ont pu être lues et donnent l'exemption du propriétaire.
- Une session qu'aipager n'a pas lancée (un simple `claude`, qui n'a pas de nom aipager, ou une de ses tâches d'arrière-plan) est laissée tranquille : le hook n'affiche rien et Claude Code décide comme il le ferait sans aipager, donc ses crons, `/loop` et les messages venant d'autres sessions tournent comme d'habitude. aipager n'a rien à quoi tenir une telle session : elle ne reçoit rien de Telegram. Une tâche qui porte la marque `[via Telegram` d'aipager est quand même vérifiée, tout comme une tâche dont la transcription est illisible ; ainsi, un message Telegram marqué dans une session d'aipager qui aurait perdu son nom est vérifié comme avant.
- Enfin, pour un appel qu'il laisse passer, le hook laisse une marque de courte durée dans un dossier à côté du socket d'aipager et, pendant qu'aipager tape un message dans cette session, attend que la frappe soit finie (5 secondes au plus). Claude Code affiche une demande d'autorisation dès que ce hook rend la main, et des touches tapées à ce moment y répondraient : l'Entrée d'un message choisit « Yes ». De son côté, aipager attend la fin d'un appel passé juste avant qu'il commence à taper, et un message qui tombe quand même sur une demande n'est pas tapé : il attend (👀) et part à Claude une fois qu'on a répondu à la demande.

Côté aipager, l'appel devient une ligne sur la carte d'activité (l'appel d'un sous-agent va sur la ligne de cet agent), et un `Write` ou un `Edit` affiche un aperçu du diff quand `/settings` → Aperçus des diffs est activé (désactivé par défaut). Un appel `AskUserQuestion` devient la question avec un bouton par option ; une question posée par un agent d'aide de Claude Code alors qu'aucune tâche ne tourne n'est pas affichée (ce n'est pas Claude qui vous demande quelque chose). L'appel `Agent` de Claude lui-même laisse son `subagent_type` et sa `description` pour l'agent qu'il lance, et l'appel d'un sous-agent est la dernière activité de cet agent : les deux s'affichent dans l'état sous une réponse pendant que l'agent tourne en arrière-plan.

### <a id="permissionrequest"></a>`PermissionRequest`

Claude Code va demander une autorisation. La carte d'activité devient la demande, avec la vraie commande ou le vrai chemin sous la description qu'en donne Claude (voir [commandes → demandes d'autorisation](commands.md#permission-prompts)) : Autoriser, Refuser, Arrêter, et Toujours autoriser seulement quand Claude Code propose une vraie règle à retenir.

Le hook répond lui-même à la demande quand il le peut. Il ouvre un socket de réponse de courte durée, envoie son adresse avec l'événement, et attend votre appui jusqu'à 20 secondes. Claude Code affiche en même temps sa propre boîte de dialogue dans le terminal (pour l'appel d'un sous-agent, seulement une fois le hook terminé). Un appui à temps revient comme une décision `PermissionRequest` (autoriser, autoriser avec la règle, ou refuser), qui ferme cette boîte de dialogue. Si aucun appui n'arrive à temps, le hook dit à aipager que l'attente est finie (`permission_reply_timeout`) et n'affiche rien ; il n'affiche rien non plus quand aipager est injoignable ou que quelque chose échoue sur ce chemin. Dans une session qu'aipager n'a pas lancée, il n'attend pas du tout : aipager ignore cette session, donc aucun appui ne peut arriver. La boîte de dialogue attend alors dans le terminal, et un appui plus tard y répond en tapant les touches. Pour l'appel d'un agent en arrière-plan, cette boîte de dialogue n'apparaît qu'une fois le hook terminé : un appui dans les premières secondes qui suivent est donc refusé tant qu'elle n'est pas à l'écran. Le journal d'audit (`~/.claude/aipager-audit.jsonl`) note par quelle voie chaque appui a répondu, `"via": "hook_decision"` ou `"via": "keystroke_fallback"`.

Un `PermissionRequest` qui arrive pendant qu'une autre demande est ouverte est affiché lui aussi, comme son propre message sous la carte d'activité. La même boîte de dialogue reçue une deuxième fois (même demandeur, même outil et même appel, ou même entrée) n'est affichée qu'une fois. Claude Code exécute aussi ce hook pour un `AskUserQuestion` ; cette question est déjà affichée depuis son `PreToolUse`, elle n'est donc jamais affichée une deuxième fois. La boîte de dialogue d'un agent en arrière-plan n'apparaît dans le terminal qu'une fois que son hook a cessé d'attendre, sous toute boîte de dialogue déjà ouverte ; c'est pourquoi un appui ne tape des touches que dans la demande que Claude Code affiche en premier (voir [commandes → demandes d'autorisation](commands.md#permission-prompts)).

### <a id="posttooluse--posttoolusefailure"></a>`PostToolUse` / `PostToolUseFailure`

Un outil a fini, ou a échoué. Sa ligne sur la carte d'activité se fige (un échec est marqué sur la ligne), et une réponse à une demande ouverte est remarquée : un ancien appui sur Autoriser ou Refuser pour elle ne tape plus rien ensuite. La session garde les 200 lignes d'outil les plus récentes.

Un appel `Bash` que Claude Code a mis en arrière-plan indique un `backgroundTaskId`. aipager le suit alors comme une commande en arrière-plan (seulement celles de la boucle principale : un appel qui porte `agent_id` appartient à ce sous-agent) jusqu'à ce que sa fin soit vue : un `<task-notification>` avec un `<status>` (dans le message qui réveille Claude, ou dans l'historique de la conversation quand il arrive en pleine tâche), un `TaskStop` ou un `KillShell` de son identifiant, la fin de la session, ou deux heures (`AIPAGER_BG_SHELL_MAX_TRACK`, en secondes, par défaut 7200). Voir [commandes](commands.md#idle-responses) pour sa ligne sur la carte.

Un appel `Agent` (ou `Task`) fait à l'intérieur d'un sous-agent (son événement porte `agent_id`) donne l'ID de l'agent qu'il a lancé. aipager retient quel agent a lancé lequel, et peut ainsi distinguer un agent qui s'est arrêté pour attendre son propre agent d'un agent qui a fini (voir `SubagentStart` / `SubagentStop` plus bas).

Après un `SendUserFile` qui a tourné, aipager copie aussitôt ses fichiers, une fois par appel et seulement pendant une tâche qui a commencé par un prompt, à partir de la liste que montrait son `PreToolUse` (jamais du résultat de l'outil), en vérifiant chacun à nouveau ; les copies sont envoyées après la réponse de la tâche, une fois l'appel trouvé dans l'historique qu'aipager a noté pour la tâche, écrit pendant cette tâche ([sécurité](security.md#files-claude-sends), [commandes](commands.md#files-claude-sends)). Une tâche que Claude Code commence sans hook (un message qu'il prend ensuite, le retour d'un hook Stop) compte dès que l'historique montre son début.

### <a id="notification"></a>`Notification`

aipager lit le `notification_type` de Claude Code :

- `permission_prompt` : un signal plus lent et plus ancien d'une demande d'autorisation. Il n'affiche la demande que si aucune demande n'est ouverte : s'il y en a une, c'est la boîte de dialogue que `PermissionRequest` a déjà affichée.
- `idle_prompt` pendant qu'une demande d'autorisation ou une question attend : la session reste en attente, et la discussion reçoit `⬆️ jim · attend toujours votre réponse plus haut`, une fois par attente.
- `idle_prompt` sinon : traité comme `Stop` (ci-dessous). Il rattrape une tâche dont le `Stop` s'est perdu ; une réponse déjà livrée n'est jamais renvoyée.

### <a id="stop"></a>`Stop`

La tâche est terminée. La session devient prête, la carte d'activité se fige comme le dit votre affichage, et la réponse de Claude est envoyée (prise dans le `last_assistant_message` de l'événement, sinon dans l'historique de la conversation). Les messages retenus en attendant la fin de la tâche partent ensuite. Les agents et les commandes en arrière-plan qui tournent encore gardent le travail ouvert : la carte reste comme état du travail et la réponse se termine par un état en direct de ce travail : ce que fait chaque agent et combien de commandes en arrière-plan du travail tournent (voir [commandes → agents qui travaillent encore](commands.md#agents-still-running-when-the-answer-goes-out)). Le hook efface d'abord la marque de tâche ouverte, sauf si Claude garde encore un message en attente qui devient tout de suite la tâche suivante.

### <a id="stopfailure"></a>`StopFailure`

La tâche s'est terminée sur une erreur de l'API. La session devient prête et la réponse, s'il y en a une, est livrée comme pour `Stop` ; une erreur connue (serveurs surchargés, limite de débit, ...) est affichée avec des mots simples.

### <a id="subagentstart--subagentstop"></a>`SubagentStart` / `SubagentStop`

Un sous-agent a démarré ou s'est terminé. Chacun a sa propre ligne sur la carte d'activité, `🤖 <type> · <activity> · <elapsed>`, avec ses propres appels d'outil repliés en dessous (le plus récent toujours affiché après la partie repliée), et se fige en `✅ 🤖 <type> · N outils utilisés · <elapsed>` quand il s'arrête. `SubagentStart` ne dit pas quel agent l'a lancé : aipager le rattache à l'appel `Agent` (`PreToolUse`) de son type qui attend. Quand tous ces appels viennent d'un même agent, le nouvel agent est rattaché à cet agent tout de suite (sa ligne sur la carte devient `🤖 pipeline-runner › ship-tester`, et il se range sous cet agent dans l'état sous une réponse) ; quand ils viennent d'agents différents, rien n'est rattaché tant que le `PostToolUse` de l'agent qui l'a lancé ne le nomme pas. La description d'un appel n'est utilisée que quand exactement un appel de ce type attend. Un sous-agent dont le `SubagentStop` n'arrive jamais est retiré une fois qu'il est resté silencieux 30 minutes (`AIPAGER_SUBAGENT_SILENCE`, en secondes ; aucun événement d'aucune sorte qui porte son identifiant). Un agent au travail envoie des événements d'outil toutes les quelques secondes, donc cela ne ramasse qu'un agent dont l'arrêt a été manqué (un redémarrage, un datagramme perdu) ; un seul appel d'outil qui dure 30 minutes sans aucun événement sous l'identifiant de cet agent le ramasse aussi. `AIPAGER_SUBAGENT_TTL` est accepté comme ancien nom du même réglage.

Un agent en arrière-plan qui s'arrête pendant qu'un agent qu'il a lancé tourne encore reçoit lui aussi un `SubagentStop`. aipager le prend comme une pause, pas comme une fin : l'agent reste en cours (sa ligne, le travail, l'état sous les réponses, la barre épinglée). Son `SubagentStart` suivant, avec le même ID, est sa reprise et n'ajoute pas de deuxième ligne ; tout appel d'outil qu'il fait lui-même compte aussi comme une reprise. Il se termine quand il s'arrête sans plus aucun de ses agents en cours. S'il n'a pas repris deux minutes après la fin du dernier d'entre eux, il n'est plus compté comme en cours, mais n'est jamais affiché comme terminé. Les agents en cours, y compris ceux qui attendent, sont gardés après un redémarrage d'aipager. Des événements `SubagentStop` sans type et avec un identifiant inconnu arrivent souvent et sont ignorés.

Les agents arrêtés avec les touches de Claude Code qui arrêtent les agents en arrière-plan (ctrl+x ctrl+k, deux fois) ne déclenchent aucun `SubagentStop`. aipager les termine lui-même : tout de suite quand son propre Arrêter a appuyé sur ces touches, quand la transcription de Claude Code reçoit sa ligne `agents_killed` (lue au `UserPromptSubmit` de la tâche que Claude Code lance alors de lui-même, dont le texte est une simple phrase sans enveloppe), ou quand `background_tasks` d'un événement `Stop` ne liste plus des agents qu'un `Stop` précédent listait. Leurs demandes ouvertes se ferment (aucun hook ne le dit), et un `SubagentStop` qui arriverait plus tard pour l'un d'eux est ignoré. Cette tâche n'est pas prise pour un message tapé dans le terminal quand le propre Arrêter d'aipager a appuyé sur ces touches, ou dès que la transcription de Claude Code montre l'arrêt.

### <a id="precompact--postcompact"></a>`PreCompact` / `PostCompact`

Claude compacte son contexte (`trigger` vaut `auto` ou `manual`). La carte d'activité affiche `🔄 name · Compactage de la conversation` (un nouveau message quand il n'y a pas de carte), pour que la pause ne ressemble pas à un plantage. `PostCompact` met fin à cet état ; la ligne `📦 name · Conversation compactée (elle était à X%)` vient du `SessionStart` qui suit, ou de la ligne d'état quand celui-ci est manqué. La ligne d'état de Claude Code affiche 0 % jusqu'au message suivant, donc la nouvelle taille n'est pas encore connue : après un compactage entre deux tâches, la ligne devient `📦 name · Conversation compactée : X% → Y%` dès que la ligne d'état la donne. La ligne d'état donne aussi l'avertissement `⚠️ name · Contexte à 82% - il sera bientôt compacté automatiquement` (avec un bouton Compacter) une fois que le contexte atteint 80 %, une seule fois par conversation : le compactage ne le répète pas, et une nouvelle conversation (après `/clear`, par exemple) le reçoit à nouveau.

### <a id="messagedisplay"></a>`MessageDisplay`

Le texte de Claude lui-même au moment où il arrive à l'écran. L'historique de la conversation n'est écrit qu'après chaque série d'appels d'outil, donc c'est la seule source à jour de ce que dit Claude, et c'est ce qui fait défiler ses commentaires dans la carte d'activité. Le texte d'un sous-agent (tout événement qui porte son `agent_id`) n'est jamais pris pour celui de Claude : il n'arrive jamais dans les commentaires de la carte d'activité, ni dans la Mini App, ni dans le journal de la tâche, et devient la dernière activité de cet agent dans l'état sous une réponse. Le hook n'ajoute pas de données de ligne d'état à cet événement : Claude Code l'attend pendant qu'il dessine, et il se déclenche plusieurs fois par message.

### <a id="premodelswitch"></a>`PreModelSwitch`

Claude Code 2.1.251 et les versions suivantes le déclenchent avant de changer de modèle. Le contenu porte `from_model`, `to_model`, `requested_model` et `source` (`command` pour un `/model` tapé, ou `picker` ou `sdk`). Claude Code demande en général « Switch model? » avant un changement, parce que la réponse suivante doit relire toute la conversation. Un hook qui répond `permissionDecision: "allow"` laisse le changement se faire sans cette question.

`aipager-hook` ne répond `allow` que pour un changement qu'aipager a tapé lui-même, depuis le contrôle Modèle de la Mini App ou le clavier des modèles. Tout autre changement ne reçoit pas de réponse, donc Claude Code demande comme toujours. Cela couvre le `/model` que tape l'opérateur dans le terminal, le sélecteur, et un changement par le SDK.

aipager reconnaît ses propres changements grâce à un fichier marqueur. Juste avant de taper `/model <name>`, aipager écrit `aipager-modelswitch-<session>.json` :
- il va dans le dossier qui contient le socket de contrôle (normalement `$XDG_RUNTIME_DIR`) ;
- il est écrit de façon atomique, avec les droits 0600 ;
- il nomme le modèle et l'identifiant de la session Claude ;
- il expire au bout de 30 secondes.

Le hook ne répond `allow` que si tout ceci est vrai :
- le marqueur est un fichier qui vous appartient, et pas un lien symbolique ;
- il n'a pas expiré ;
- il est pour la même session aipager et le même identifiant de session Claude ;
- son modèle est égal à `requested_model` ou à `to_model`, sans tenir compte des majuscules ;
- `source` vaut `command`.

Le hook prend alors le marqueur avec un renommage atomique, pour qu'il ne serve qu'une seule fois. La vérification lit un fichier local, sans socket et sans attente. L'événement n'est pas transmis à aipager.

Claude Code 2.1.101 et les versions suivantes ignorent les événements de hook qu'ils ne connaissent pas, donc les versions plus anciennes sans `PreModelSwitch` ne sont pas touchées. Un cas peut encore afficher la question : un changement vers ou depuis `opusplan` peut faire demander deux fois au hook par Claude Code, et seule la première demande trouve le marqueur, donc Claude Code demande « Switch model? » dans le terminal.

## <a id="the-status-line"></a>La ligne d'état

Ce n'est pas un événement de hook : Claude Code lance la commande `statusLine`, `aipager-statusline` (`aipager.dtach.statusline_notify:main`), chaque fois qu'il redessine sa ligne d'état. La commande :

- écrit le JSON d'état de Claude Code dans `/tmp/claude-status-<session>.json` (lu par le hook pour `sl_tokens`, par `aipager status` et par aipager) ;
- envoie à aipager un datagramme `statusline` avec le modèle (son nom et son id), l'effort en vigueur (vide quand le modèle n'en a pas), le % de contexte, le coût, les nombres de tokens et les lignes ajoutées et retirées, qui alimentent la carte d'activité, `/status`, la Mini App, la vérification qu'un changement de modèle ou d'effort a bien eu lieu, et l'avertissement de contexte ;
- affiche la ligne d'état du terminal : `[name] Opus 5.5 | 42% ctx | $1.23`.

## <a id="aipagers-own-datagrams"></a>Les datagrammes d'aipager lui-même

En plus des événements de hook, les programmes d'aide envoient à aipager quelques messages à eux sur le même socket :

| Message | Envoyé par | Quand |
|---|---|---|
| `queue_pickup` | hook | À `UserPromptSubmit` : quels messages Telegram Claude a pris. |
| `safety_blocked` | hook | À `PreToolUse`, quand la vérification de sécurité a refusé l'appel. |
| `send_files_refused` | hook | À `PreToolUse`, quand des fichiers que Claude voulait envoyer ont été refusés : chaque fichier et la raison, pour le journal d'audit. |
| `permission_reply_timeout` | hook | Une attente de `PermissionRequest` s'est terminée sans appui. |
| `statusline` | ligne d'état | À chaque redessin de la ligne d'état. |
| `hook_memory_cap_hit` | hook, ligne d'état | Le processus a atteint sa limite de mémoire. |
| `report_error` | hook, commandes `aipager` | Il a rencontré une erreur : seulement le type de l'erreur et son endroit dans le code d'aipager, jamais le contenu de l'événement, pour les [rapports de problèmes](problem-reports.md). |

## <a id="the-permission-flow"></a>Le parcours d'une demande d'autorisation

```
claude              aipager-hook             aipager daemon          Telegram
  |                      |                         |                     |
  | PermissionRequest    |                         |                     |
  |--------------------->| opens a reply socket    |                     |
  |                      |------------------------>| busy card becomes   |
  |                      |                         | the prompt          |
  |                      |                         |-------------------->|
  |                      |                         |   you tap Allow     |
  |                      |                         |<--------------------|
  |                      |   allow (reply socket)  | audit log           |
  |                      |<------------------------|                     |
  |  decision: allow     |                         |                     |
  |<---------------------|                         |                     |
  | tool runs            |                         |                     |
```

Sans appui dans les 20 secondes, le hook n'affiche rien et Claude Code affiche sa propre boîte de dialogue ; un appui plus tard tape la réponse dans cette boîte de dialogue par le terminal de la session (`dtach -p`). Dans les deux cas, l'appui est noté dans le journal d'audit et publié sous la carte (`✅ jim · Autorisé · @alice · Bash: ls -la /tmp`).

## <a id="see-also"></a>Voir aussi

- [Architecture](architecture.md) : où se place le récepteur des hooks.
- [Commandes du bot → demandes d'autorisation](commands.md#permission-prompts) : le côté que vous voyez.
- [Modèle de sécurité](security.md) : ce que la vérification de sécurité couvre et ne couvre pas.
