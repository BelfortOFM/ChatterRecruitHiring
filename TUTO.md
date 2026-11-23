# TUTO — Installer et faire marcher le bot de recrutement Discord (ChatterRecruit)

Ce tuto est **la suite** de celui de ChatterShiring (le bot de diffusion Telegram).
Si tu ne l'as pas encore fait, installe d'abord ChatterShiring — tu y as appris les
bases : Terminal, Python, venv, `.env`, créer un bot via @BotFather. On réutilise
exactement les mêmes réflexes ici, donc ce tuto va plus vite sur ces étapes-là et
se concentre sur ce qui est nouveau : **Discord**, et le lien entre les deux bots.

Comme pour ChatterShiring, ce que tu installes ici est une **copie d'exercice** :
tu vas créer ton propre bot Telegram, ta propre application Discord et ton propre
serveur Discord de test. À la fin, tu auras un système de recrutement complet qui
t'appartient entièrement, que tu comprends et que tu sais faire tourner seul.

---

## 0. C'est quoi, ce bot ?

**ChatterRecruit** fait passer un candidat chatter par un parcours de recrutement
complet, du premier contact jusqu'à la décision, en **15 minutes maximum** :

> Un candidat écrit en DM au bot **Telegram** → il reçoit un code + un lien
> d'invitation Discord → il rejoint le serveur, se vérifie (captcha), entre son
> code → le bot **Discord** lui fait passer des questions rapides, un test de
> frappe, un test de connexion, un test de mise en situation (chatting) et un
> petit quiz → une **IA (DeepSeek ou Claude)** note ses réponses de chatting →
> le bot calcule un score final et décide automatiquement : **pré-accepté**,
> **refusé**, ou **revue manuelle**.

Contrairement à ChatterShiring (un seul bot), il y a ici **un seul programme**
(`main.py`) qui fait tourner **deux bots en même temps**, chacun avec sa propre
identité et son propre token :

1. **Le bot Telegram** : très simple, c'est juste la porte d'entrée. Il génère un
   code unique par candidat et renvoie le lien d'invitation Discord. Il ne pose
   aucune question lui-même.
2. **Le bot Discord** : c'est lui qui fait tout le travail — construit son propre
   serveur (rôles, salons) tout seul au premier lancement, fait passer les tests,
   appelle l'IA pour noter, et prend la décision finale.

Les deux bots partagent la **même base de données** (le code généré côté Telegram
est celui que le candidat retape côté Discord pour relier les deux).

---

## 1. Ce qu'il te faut avant de commencer

- [ ] Un Mac, Python 3.11+ déjà installé (voir le tuto ChatterShiring, section 2,
      si ce n'est pas encore fait).
- [ ] Ton propre compte Telegram (pour créer le bot d'entrée).
- [ ] Ton propre compte Discord.
- [ ] Un **serveur Discord à toi**, rien que pour tester (créable en 30 secondes
      depuis l'app Discord : bouton `+` en bas à gauche → "Créer un serveur").
      N'utilise jamais un serveur de production pour un essai : le bot va créer
      des rôles, des salons et des messages dessus.
- [ ] Une clé API **DeepSeek** (gratuite à la création, paiement à l'usage très
      faible — quelques centimes pour des dizaines de tests).
- [ ] `tesseract` installé (lit le texte dans les captures d'écran envoyées par
      les candidats) : `brew install tesseract tesseract-lang`. Si tu n'as pas
      Homebrew, regarde la section 17 de dépannage.
- [ ] Environ 45 minutes la première fois (un peu plus long que ChatterShiring,
      il y a deux bots à brancher).

---

## 2. Ouvrir le dossier du bot dans le Terminal

```bash
cd "~/discord-recruit-hiring"
pwd
ls
```

Tu dois voir `main.py`, `requirements.txt`, `config.yaml`, `src/`, `data/`.

---

## 3. Créer l'environnement virtuel et installer les dépendances

Mêmes commandes que pour ChatterShiring :

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Puis installe `tesseract` si ce n'est pas déjà fait (voir section 1) :

```bash
brew install tesseract tesseract-lang
```

---

## 4. Créer le bot Telegram (identique à ChatterShiring)

1. Sur Telegram, ouvre **@BotFather**, envoie `/newbot`.
2. Donne un nom (ex : `Recrutement Test`) puis un username finissant par `bot`
   (ex : `MonRecrutementTestBot`).
3. BotFather te donne un token du type `7123456789:AAHxxxxxxxxxxxxxxxxxxxxxxx`.
   **C'est ton `TELEGRAM_BOT_TOKEN`.**

⚠️ Ne le partage jamais publiquement.

---

## 5. Créer l'application Discord et récupérer le token du bot

1. Va sur https://discord.com/developers/applications (connecté avec ton
   compte Discord).
2. Clique **New Application**, donne un nom (ex : `ChatterRecruit Test`),
   accepte les conditions, clique **Create**.
3. Dans le menu de gauche, va sur l'onglet **Bot**.
4. Clique **Reset Token** (ou **Add Bot** si ce n'est pas déjà fait), confirme.
   Discord affiche une longue chaîne : **c'est ton `DISCORD_BOT_TOKEN`.**
   Copie-la tout de suite (elle ne sera plus jamais réaffichée en clair).
5. Toujours sur cette page, active ces 3 cases dans **Privileged Gateway
   Intents** (indispensables, le bot ne fonctionnera pas sans) :
   - **Server Members Intent**
   - **Message Content Intent**
   - **Presence Intent** (optionnel mais sans danger de le laisser activé)
6. Enregistre (**Save Changes** en bas de page).

⚠️ Le `DISCORD_BOT_TOKEN` donne un accès total au bot. Ne le partage jamais.

---

## 6. Inviter le bot sur ton serveur de test

1. Toujours dans l'application, va dans l'onglet **OAuth2 → URL Generator**.
2. Dans **Scopes**, coche `bot`.
3. Dans **Bot Permissions** qui apparaît en dessous, coche :
   - Manage Roles
   - Manage Channels
   - View Channels
   - Send Messages
   - Manage Messages
   - Embed Links
   - Attach Files
   - Read Message History
   - Create Invite
   - Moderate Members (nécessaire pour le captcha anti-bot)
4. En bas, une URL se génère automatiquement. Copie-la, colle-la dans ton
   navigateur, choisis ton **serveur de test** dans la liste, clique
   **Continuer** puis **Autoriser**.
5. Le bot apparaît maintenant dans la liste des membres de ton serveur (hors
   ligne pour l'instant, c'est normal, on ne l'a pas encore lancé).

---

## 7. Récupérer l'ID de ton serveur (DISCORD_GUILD_ID)

1. Dans l'app Discord, va dans **Réglages utilisateur → Avancés** et active
   **Mode développeur**.
2. Fais un clic droit sur l'icône de ton serveur de test (dans la colonne de
   gauche) → **Copier l'identifiant du serveur**.
3. Ce nombre est ton **`DISCORD_GUILD_ID`**.

Récupère de la même façon ton propre ID (clic droit sur ton pseudo → **Copier
l'identifiant utilisateur**) : c'est ton **`ADMIN_DISCORD_ID`**, celui qui
recevra les notifications de décision dans le salon admin.

---

## 8. Créer une clé API DeepSeek

1. Va sur https://platform.deepseek.com, crée un compte.
2. Section **API keys**, clique **Create new key**, donne-lui un nom, copie la
   clé affichée (elle commence par `sk-`).
   **C'est ton `DEEPSEEK_API_KEY`.**
3. Ajoute un petit crédit (quelques euros suffisent largement pour tester —
   le scoring IA coûte une fraction de centime par candidat, voir le détail
   des tarifs dans `config.yaml` section `ai.pricing`).

---

## 9. Remplir le fichier `.env`

Toujours dans le dossier du projet :

```bash
cp .env.example .env
open -e .env
```

Remplis chaque ligne :

| Variable              | Valeur à mettre                              | Récupérée à l'étape |
|------------------------|-----------------------------------------------|----------------------|
| `TELEGRAM_BOT_TOKEN`   | Token donné par @BotFather                    | 4                    |
| `DISCORD_BOT_TOKEN`    | Token de l'onglet Bot (Developer Portal)      | 5                    |
| `DISCORD_GUILD_ID`     | ID de ton serveur de test                     | 7                    |
| `DEEPSEEK_API_KEY`     | Clé commençant par `sk-`                      | 8                    |
| `ADMIN_DISCORD_ID`     | Ton propre ID Discord                         | 7                    |

Laisse `DATABASE_URL`, `LOG_LEVEL` et `UPLOAD_DIR` tels quels (valeurs par
défaut correctes). Enregistre (`Cmd + S`) puis ferme.

> 💡 `config.yaml` (à côté de `.env`) règle tout le **contenu** du bot — les
> questions, les textes, les seuils de décision — sans toucher au code. Tu
> peux le parcourir et l'adapter une fois que tout fonctionne, mais ce n'est
> pas nécessaire pour le premier lancement.

---

## 10. Créer la base de données

```bash
python -c "from src.db import init_db; init_db()"
```

Aucun message ne doit s'afficher si tout va bien (ça veut dire que le fichier
`data/db/chatter.db` a été créé).

---

## 11. Lancer le bot pour la première fois

```bash
python main.py
```

Tu dois voir des lignes de log qui se terminent par quelque chose comme :

```
discord_setup_complete
```

**Laisse ce Terminal ouvert** — c'est lui qui fait vivre les deux bots. Va tout
de suite vérifier sur ton serveur Discord de test : le bot doit apparaître
**en ligne**, et il a dû créer tout seul :

- une catégorie **🔒 RECRUTEMENT**
- 3 salons : **#👋-bienvenue**, **#🚀-commencer**, **#🔔-admin-notifications**
- 5 rôles : `Candidat`, `Pré-accepté`, `Recruteur`, `Vérifié`, `À vérifier`
- un message avec un bouton de vérification dans `#bienvenue`

Si rien de tout ça n'apparaît → section **17. Dépannage**.

---

## 12. Donne-toi le rôle Recruteur

Pour voir le salon `#admin-notifications` (réservé aux recruteurs), attribue-toi
manuellement le rôle **Recruteur** : clic droit sur ton propre pseudo dans la
liste des membres → **Rôles** → coche `Recruteur`.

---

## 13. Tester le parcours complet (en tant que candidat)

Le plus simple pour tester en entier : utilise un **deuxième compte Discord**
(ou demande à quelqu'un) pour jouer le rôle du candidat, pendant que tu observes
avec ton compte principal (qui a le rôle Recruteur).

1. **Côté Telegram** : le candidat ouvre une conversation avec ton bot Telegram
   (`/start` ou n'importe quel message). Il reçoit un message avec un **code** à
   8 caractères et un **lien d'invitation** Discord.
2. **Côté Discord** : il clique le lien, rejoint ton serveur de test.
3. Dans `#bienvenue`, il clique le bouton de vérification (captcha maison —
   une petite question, pas de case à cocher Discord natif) → il reçoit le
   rôle **Vérifié**, le salon `#commencer` lui apparaît.
4. Dans `#commencer`, il clique **Accepter & commencer** → une fenêtre lui
   demande son **code Telegram** (3 essais max) → une fois validé, le bot lui
   ouvre un **salon privé** rien que pour lui et le parcours démarre :
   - questions rapides (pays, français courant, dispo, matériel…)
   - test de frappe (10fastfingers) + test de connexion (speedtest) + capture
     de ses stats passées
   - test de chatting : 10 mises en situation
   - scénario avancé + petit quiz
5. À la fin, l'IA note les réponses de chatting, le bot calcule le score final
   et affiche la décision au candidat **et** la publie dans
   `#admin-notifications`.

---

## 14. Lire la décision et les critères

Les seuils de décision sont dans `config.yaml`, section `decision` :

- score ≥ 65 → **pré-accepté**
- score < 40 → **refusé**
- entre les deux (ou suspicion de triche élevée) → **revue manuelle**

Le détail du score (sous-notes chatting/expérience/communication + raison de
suspicion éventuelle) est visible dans le dossier du candidat, posté dans
`#admin-notifications`.

---

## 15. Garder le bot actif en continu

Même logique que ChatterShiring : le bot ne tourne que pendant que
`python main.py` est lancé.

- **Mode simple** : laisse le Terminal ouvert, ne ferme pas ta session Mac.
- **Arrêter proprement** : `Ctrl + C` dans ce Terminal.
- **Mode avancé (24/7, Terminal fermé)** : possible via `launchd` ou un panel
  type HUBMAC — hors cadre de ce tuto, dis-moi si tu veux qu'on le mette en
  place une fois que tu as confirmé que tout fonctionne en mode simple.

---

## 16. Aide-mémoire — relancer le bot un autre jour

```bash
cd "~/discord-recruit-hiring"
source .venv/bin/activate
python main.py
```

---

## 17. Dépannage — problèmes fréquents

**Le bot reste hors ligne sur Discord après `python main.py`**
→ `DISCORD_BOT_TOKEN` mal copié dans `.env`, ou les **Privileged Gateway
Intents** (étape 5) pas activés sur le Developer Portal.

**`RuntimeError: Le bot n'est pas membre du serveur ...`**
→ Le bot n'a pas été invité sur le bon serveur, ou `DISCORD_GUILD_ID` ne
correspond pas à ton serveur de test. Revérifie les étapes 6 et 7.

**`RuntimeError: DEEPSEEK_API_KEY manquante dans .env`**
→ Clé absente ou mal copiée. Revérifie l'étape 8. (Tu peux aussi passer
`ai.mock: true` dans `config.yaml` pour tester tout le parcours **sans** appel
IA réel, le temps de brancher la clé — le score sera alors factice.)

**Le candidat ne reçoit jamais son code sur Telegram**
→ `TELEGRAM_BOT_TOKEN` mal copié, ou le bot Telegram n'a jamais été démarré
(vérifie les logs de `python main.py`, tu dois voir une ligne liée à Telegram
juste après `db_initialized`).

**Le code entré sur Discord est toujours refusé**
→ Vérifie qu'il n'y a pas d'espace copié avec le code, et que c'est bien le
dernier code reçu (si le candidat a redémarré la conversation Telegram
plusieurs fois, seul le code le plus récent reste valable).

**`ModuleNotFoundError` au lancement**
→ Le venv n'est pas activé, ou les dépendances pas installées :
```bash
source .venv/bin/activate
pip install -r requirements.txt
```

**Erreur liée à `pytesseract` / `TesseractNotFoundError`**
→ `tesseract` n'est pas installé : `brew install tesseract tesseract-lang`.
Si Homebrew n'est pas installé, va sur https://brew.sh et suis les
instructions de la page d'accueil avant de relancer la commande.

**Je veux repartir de zéro sur le serveur Discord de test**
→ Supprime `data/guild_setup.json`, supprime manuellement les rôles/salons
créés sur ton serveur Discord, relance `python main.py` : tout est recréé
proprement.

---

## 18. Rappels sécurité

- `.env` contient des secrets (tokens Telegram et Discord, clé DeepSeek) qui
  donnent un accès total à tes comptes/bots. **Ne le mets jamais sur GitHub**
  (déjà exclu via `.gitignore`, ne force jamais son ajout).
- Les dossiers de candidats contiennent des **données personnelles** (captures
  d'écran, réponses). `config.yaml → retention.days` les purge automatiquement
  au bout de 30 jours — ne désactive pas cette purge sans bonne raison.
- Ne teste jamais ce bot sur un serveur Discord de production — il crée et
  réorganise des rôles/salons automatiquement.
