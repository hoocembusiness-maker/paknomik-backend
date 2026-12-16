# Phase 4 : Hub de communication des fournisseurs

Statut : **lots A et B construits** (décembre 2026, sections 13 et 14), **non encore publiés** et jamais essayés
avec une vraie boîte. Les lots C et D restent à faire.
Base : [ARCHITECTURE.md](ARCHITECTURE.md) (espace fournisseur, rôles) et le hub actuel de l'équipe
Paknomik (`communication_hub`, en ligne et utilisé avec e-mail, WhatsApp, Messenger, Instagram).

## 1. Ce qui existe déjà

Le hub actuel est **réservé à l'équipe Paknomik** : un seul compte par canal, une seule équipe, accès
par la permission `communications.read`. Il sait recevoir et envoyer sur les quatre canaux, garder
l'historique, ajouter des notes internes, attribuer une conversation et lier une conversation à un
dossier. Ses vérifications de signature, ses envois et ses analyses de messages sont réutilisables.

Ce qui manque pour les fournisseurs : **un espace par fournisseur** (isolation), **des comptes de canaux
par fournisseur** avec jetons chiffrés, des droits responsable / commercial, et le rattachement au CRM.

## 2. Décision d'architecture principale

**Tables séparées pour les fournisseurs, dans l'application `crm`** (et non une colonne ajoutée au hub
Paknomik).

| | Séparées (proposé) | Même table que le hub Paknomik |
|---|---|---|
| Isolation entre fournisseurs et avec l'équipe Paknomik | Par construction : une requête du hub Paknomik ne peut pas lire une conversation fournisseur | Dépend d'un filtre à ne jamais oublier |
| Code dupliqué | Un peu (modèles, liste, notes) | Moins |
| Risque en production | Faible : tables nouvelles, hub actuel intact | Migration d'une table vivante |

On réutilise seulement les briques sans données : vérification de signature, lecture des messages
Meta, envoi, découpage des fils d'e-mail. Elles sont déplacées derrière une interface commune
(section 4), sans changer le comportement du hub actuel.

## 3. Modèle de données

Toutes les tables portent `supplier` et sont lues uniquement par `crm.access.visible(...)`.

| Table | Contenu |
|---|---|
| `crm.ChannelAccount` | Un compte de canal : `supplier`, `channel`, nom affiché, identifiant externe (numéro, page, boîte), `status` (`not_connected`, `connected`, `error`, `disabled`), dernière synchronisation, dernière erreur, `owner_member` (vide = compte partagé de l'entreprise), jetons chiffrés |
| `crm.Conversation` | `supplier`, `channel_account`, `channel`, `external_id` (unique avec le compte), `contact`, `company`, `assigned_to`, `status` (`open`, `pending`, `resolved`, `archived`), `priority`, `unread_count`, `last_message_at`, dates. Contrainte unique `(channel_account, external_id)` |
| `crm.Participant` | Qui participe : contact, membre, adresse externe |
| `crm.Message` | `conversation`, `direction`, `body`, `external_id` (unique par compte), `sent_at`, `delivery_status` (`queued`, `sent`, `delivered`, `read`, `failed`) avec sa date, `sent_by` |
| `crm.Attachment` | `message`, type, nom, taille, fichier (stockage privé), identifiant externe |
| `crm.InternalNote` | `conversation`, auteur, texte, mentions. **Table à part des messages** : aucune route d'envoi ne la lit |
| `crm.AssignmentChange` | Historique : ancien et nouveau responsable, auteur, date, motif |
| `crm.IdentityLink` | Identifiant externe d'un client (numéro, e-mail, identifiant Meta) → `contact`, avec l'état `suggested`, `confirmed` ou `unverified` |
| `crm.WebhookEvent` | Événement reçu : canal, identifiant d'événement (unique), contenu, état, nombre d'essais, prochaine tentative, erreur |
| `crm.Notification` | `supplier`, destinataire, type, objet lié, lue ou non |

Les états `open / pending / resolved / archived` remplacent `open / pending / closed` du hub Paknomik
**uniquement dans les tables fournisseurs**.

## 4. Connecteurs

Chaque canal est un module avec la même interface :

| Méthode | Rôle |
|---|---|
| `capabilities()` | Ce que le canal sait faire : pièces jointes, accusés de réception, modèles, fenêtre de réponse |
| `connect(account, ...)` / `disconnect` | Association du compte, avec état affiché |
| `verify(request)` | Signature du webhook |
| `parse(payload)` | Événements normalisés : message, statut, erreur |
| `send(conversation, message)` | Envoi, avec la limite du canal |
| `health_check()` | État réel du compte, utilisé par l'écran « Connexions » |

Les différences entre canaux ne sont **pas cachées** : l'interface lit `capabilities()` et grise
ce qui n'existe pas (par exemple les accusés de lecture, ou répondre après la fenêtre de 24 heures).

Un connecteur sans identifiants affiche **« Non connecté »**. Il n'existe **aucun faux succès** :
le mode test envoie à un faux serveur local, et l'interface écrit « mode test ».

## 5. Réception et traitement

Détail dans [WEBHOOK-ARCHITECTURE.md](WEBHOOK-ARCHITECTURE.md). En résumé : la route publique vérifie la
signature, enregistre l'événement brut dans `WebhookEvent`, répond tout de suite, et un traitement
séparé le transforme en conversation et message, une seule fois, avec nouvelles tentatives.

## 6. Identification du client

À chaque message entrant, dans l'ordre :

1. Le canal et les identifiants disponibles (numéro, e-mail, identifiant Meta) sont extraits.
2. Recherche d'un `IdentityLink` confirmé du même fournisseur : conversation rattachée à ce contact.
3. Sinon, recherche **exacte** d'un contact ou d'une entreprise du fournisseur : même e-mail
   (en minuscules), même numéro (chiffres seuls, indicatif pays pris en compte).
4. Une correspondance exacte crée un `IdentityLink` **suggéré** que le fournisseur confirme d'un clic ;
   elle est confirmée automatiquement seulement pour un e-mail ou un numéro identique à un contact
   que le fournisseur a lui-même saisi.
5. Sinon, un contact **non vérifié** est créé (visible comme tel).
6. Fusion et liaison manuelles : responsable seulement, avec trace dans le journal.

**Jamais de fusion automatique sur un nom, ni sur un nom d'entreprise proche.**

## 7. Collaboration

- Le **responsable** voit toutes les conversations, attribue, réattribue, supervise.
- Le **commercial** voit celles qui lui sont attribuées et celles de ses propres comptes de canal.
  Une conversation hors de sa portée répond « introuvable ».
- Attribution et réattribution écrites dans `AssignmentChange`.
- Notes internes avec mentions `@membre` : la mention crée une notification ; la note n'est jamais
  envoyée (test automatique : aucun envoi ne contient une note).
- Les messages de la messagerie Paknomik et des devis (RFQ) arrivent comme canal **Paknomik**, dans la
  même boîte.

## 8. Notifications

Types : nouveau message, nouveau devis, conversation attribuée, conversation sans réponse
(délai réglable), relance importante, échec de synchronisation. Livraison **dans l'application**
d'abord ; l'e-mail et d'autres adaptateurs suivent la même interface (`notify(event)`).

## 9. Interface (`/supplier/inbox`)

Boîte unifiée à trois colonnes : filtres de canal et recherche, liste de conversations, fil de messages
avec zone de réponse (notes internes dans un onglet distinct, clairement marquées), fiche client à droite
(contact, entreprise, affaires, tâches, attribution). Écran « Connexions » avec l'état réel de chaque
compte. Sur téléphone : une colonne à la fois.

## 10. Ordre de construction proposé

| Lot | Contenu | Identifiants externes |
|---|---|---|
| A | Infrastructure interne : tables, droits, API, canal Paknomik et devis, notes, attribution, notifications dans l'application, interface de la boîte | Aucun |
| B | E-mail par fournisseur (IMAP et SMTP avec mot de passe d'application), fils, pièces jointes, signature | Boîte du fournisseur |
| C | WhatsApp (Cloud API) | Compte Meta, voir [CHANNEL-INTEGRATIONS.md](CHANNEL-INTEGRATIONS.md) |
| D | Messenger et Instagram | Application Meta, examen de Meta |

Le lot A est utile seul (messagerie Paknomik et devis) et ne dépend pas des lots 3 à 5 du CRM : il
s'appuie sur `CrmContact` et `CrmCompany` actuels.

## 11. Ce qui est fonctionnel aujourd'hui, ce qui ne l'est pas

| | État |
|---|---|
| Hub de l'équipe Paknomik (4 canaux) | En ligne |
| Espace fournisseur, rôles, invitations | En ligne |
| Boîte fournisseur, comptes de canaux fournisseurs | **Non construits** |
| Connexion des canaux d'un fournisseur | Nécessite des identifiants et, pour Meta, un examen |

## 12. Questions à trancher

Proposition entre parenthèses ; sans réponse contraire, elle sera appliquée.

1. Tables séparées pour les fournisseurs ? (Oui.)
2. Traitement en tâche de fond : un second service Railway (coût mensuel) ou une commande planifiée
   toutes les minutes ? (Commande planifiée d'abord, service dédié plus tard.)
3. Le commercial voit-il les conversations non attribuées ? (Non.)
4. Délai d'une conversation « sans réponse » ? (24 heures ouvrées.)
5. Quel Premium / plan pour la boîte unifiée ? (Gratuite au lancement, comme le CRM.)

## 13. Lot A : ce qui est construit

Application `crm`, adresses sous `/api/crm/v2/inbox/` ; page `/supplier/inbox`.

| Élément | État |
|---|---|
| Conversations (messages acheteur ↔ fournisseur, demandes de devis), statuts ouverte / en attente / résolue / archivée, priorité | Fait |
| Le texte reste dans les tables existantes ; la table `crm.Conversation` n'indexe que l'état, l'attribution et les dates | Choix du lot A (pas de copie) |
| Responsable voit tout, commercial voit ses conversations attribuées, une conversation hors de portée répond « introuvable » | Fait, testé entre fournisseurs et entre commerciaux |
| Réponse au client (messages) | Fait. Les demandes de devis se traitent toujours depuis « Demandes de devis » |
| Notes internes avec mentions (seulement les responsables et la personne en charge) | Fait, testé : jamais visibles du client |
| Attribution, réattribution, historique, ligne au journal d'audit | Fait (responsable seulement) |
| Notifications dans l'application : nouveau message, nouveau devis, attribution, mention, sans réponse | Fait. L'alerte « sans réponse » demande la commande planifiée `crm_inbox_remind` (**pas encore planifiée**) |
| Adaptateurs de notification externes (e-mail, etc.) | Interface prête (`crm/notifications.py`), aucun adaptateur branché |
| Fiche client avec les mêmes masques que le CRM | Fait |
| Écran « Connexions » avec l'état réel des canaux | Fait : seul Paknomik est « connecté », les autres « non connectés » |
| Pièces jointes, accusés de lecture, rattachement et fusion de clients (`IdentityLink`), `ChannelAccount`, `WebhookEvent` | **Lots B à D** |

Écarts connus : « Lu » n'est affiché que pour les messages envoyés à l'acheteur (le seul accusé que
Paknomik enregistre) ; un message envoyé par un commercial apparaît, dans l'ancienne page « Contacts »
d'un responsable, comme un message reçu (cette page compare l'expéditeur au compte connecté).

## 14. Lot B : e-mail du fournisseur (côté serveur)

Construit, testé avec de faux serveurs, **jamais essayé avec une vraie boîte**.

| Élément | État |
|---|---|
| `ChannelAccount` : boîte e-mail d'un fournisseur (lecture IMAP, envoi SMTP), mot de passe d'application chiffré (Fernet, clé `TOKEN_ENCRYPTION_KEY`), jamais renvoyé par une route | Fait |
| Connexion : les deux serveurs doivent accepter les identifiants, sinon rien n'est enregistré ; message d'erreur sans mot de passe | Fait |
| **Connexion simplifiée** : le fournisseur ne saisit que l'adresse et le mot de passe. Serveurs trouvés par : table de fournisseurs connus (Gmail, Outlook/Hotmail, Yahoo, Zoho, iCloud, SpaceMail) → fichier de configuration publié par le domaine (`autoconfig.<domaine>`, `/.well-known/autoconfig`) → base Thunderbird (`autoconfig.thunderbird.net`, seul le nom de domaine lui est envoyé) → **enregistrements MX du domaine** (Google Workspace, Microsoft 365, OVH, Zoho, Namecheap Private Email, Yahoo : bibliothèque `dnspython`, délai de 3 secondes, résultat gardé en mémoire une heure) → noms probables (`imap.`, `smtp.`, `mail.` + domaine). Chaque serveur passe par le contrôle des adresses internes ; un « mot de passe refusé » arrête la recherche (pas d'essais répétés) | Fait, testé avec de faux serveurs |
| Réglages avancés (serveurs, ports, sécurité, identifiant) : repliés, utilisés seulement si la détection échoue (message : « Ouvrez les Réglages avancés… ») ou s'ils sont remplis | Fait |
| Aide en français pour obtenir le mot de passe d'application selon l'adresse saisie, avec lien direct (Gmail, Outlook, Yahoo, Zoho, iCloud ; texte générique sinon). Route `inbox/accounts/detect/` (table, puis une recherche MX courte et mise en mémoire) | Fait |
| Vocabulaire : « Lire vos messages », « Envoyer vos réponses », « Adresse ou mot de passe refusé » ; plus de IMAP/SMTP dans l'interface | Fait |
| Refus des serveurs internes (localhost, réseaux privés, métadonnées cloud) contre les requêtes vers notre propre réseau | Fait (contrôle à la connexion et à chaque utilisation) |
| Lecture : commande `crm_email_sync` (boîte de réception, lecture seule `BODY.PEEK`, 30 jours à la première lecture, 50 messages par passage, reprise après changement d'UIDVALIDITY) | Fait, **non planifiée** |
| Fils : `In-Reply-To` / `References`, à défaut même personne + même objet normalisé sous 30 jours ; jamais l'objet seul | Fait |
| Doublons (Message-ID), copies de nos propres envois ignorées, HTML converti en texte, un e-mail illisible ne bloque pas les suivants | Fait |
| Pièces jointes : types autorisés, 10 Mo maximum, nom nettoyé, stockage privé (`CRM_PRIVATE_ROOT`), téléchargement par route contrôlée (en-têtes `nosniff`, pas d'aperçu hors images) | Fait |
| Réponse : SMTP avec en-têtes de fil, signature du compte, protection contre l'injection d'en-têtes ; un envoi échoué n'est jamais enregistré comme envoyé | Fait |
| Droits : connexion, retrait, synchronisation manuelle = responsable ; boîte rattachée à un commercial = ses conversations lui sont attribuées ; une conversation hors de portée répond « introuvable » | Fait, testé |
| Alertes : nouvel e-mail (pas à la première lecture), boîte en erreur (une seule alerte) | Fait |
| Journal d'audit : `inbox.channel_connect`, `inbox.channel_disconnect` | Fait |

Routes : `inbox/accounts/` (GET, POST), `inbox/accounts/<id>/` (PATCH, DELETE), `inbox/accounts/<id>/sync/`,
`inbox/attachments/<id>/`. Les conversations e-mail apparaissent dans `inbox/` avec `channel: email`.

**Interface (construite, non publiée)**
- Écran « Connexions » : formulaire de connexion de boîte (responsable seulement, mot de passe effacé de la page
  après l'envoi), état réel, « Lire maintenant », retrait avec confirmation. Un commercial voit l'état sans les boutons.
- Fil : les pièces jointes s'affichent et se téléchargent avec la connexion de l'utilisateur (le fichier n'a pas d'adresse publique).
- Vérifié : `tsc -b`, 96 tests du site, et dans le navigateur (liste, fil, pièce jointe, formulaire, refus d'un
  serveur interne avec message clair). Le contenu d'un fichier téléchargé n'a pas été ouvert.
- Le travail d'une autre session dans `SupplierInbox.tsx`, `inbox.css` et `UserNotificationsMenu.tsx` n'est pas publié :
  publier le lot B oblige à publier ce travail avec lui (le lot B est dans les mêmes fichiers).

**Limites de la connexion simplifiée**
- La détection par MX est construite et testée **avec un DNS simulé**, jamais avec un vrai DNS : `dnspython==2.7.0` est
  ajoutée à `requirements.txt` mais **n'est pas installée sur cet ordinateur** (l'installation locale n'a pas été
  faite). Sur Railway elle s'installe au prochain déploiement. Sans la bibliothèque, ou si le DNS échoue, la
  détection passe simplement à l'étape suivante (noms probables, puis Réglages avancés).
- Un MX qui ne correspond à aucun fournisseur connu (hébergeur local, serveur propre) donne les Réglages avancés.
  OVH : réglages « MX Plan » (`ssl0.ovh.net`) ; les offres OVH Exchange ou Pro utilisent d'autres serveurs
  **(à confirmer)**.
- Les adresses d'aide (pages de mots de passe d'application) et les serveurs de la table sont ceux connus au moment
  de l'écriture : à vérifier une fois avec chaque fournisseur. Outlook/Microsoft 365 professionnel désactive
  souvent ce type de connexion (décision de l'administrateur) : **à confirmer**. Gmail et Yahoo exigent un mot de
  passe d'application (validation en deux étapes).
- **OAuth plus tard (« Se connecter avec Google / Microsoft »)** : faisable et plus simple pour le fournisseur (aucun
  mot de passe). Il faut : une application déclarée chez Google (Cloud Console) et chez Microsoft (Entra ID) ;
  pour Gmail, l'accès aux messages est une autorisation « restreinte » qui demande la validation de l'application
  par Google, une page de confidentialité, et en général un audit de sécurité externe payant **(à confirmer)** ;
  pour Microsoft, une inscription d'application et, pour les comptes professionnels, le consentement de
  l'administrateur de l'entreprise. Côté code : flux d'autorisation, stockage chiffré des jetons de
  rafraîchissement (déjà possible avec `TOKEN_ENCRYPTION_KEY`), IMAP/SMTP avec jeton (XOAUTH2) ou API Gmail /
  Microsoft Graph. À planifier seulement après un essai réel du lot B.

**Pas encore fait (lot B)**
- Envoi de pièces jointes dans une réponse.
- Dossier d'envoyés du fournisseur : les e-mails envoyés depuis un autre logiciel ne sont pas importés.
- Rattachement du correspondant à un contact du CRM (`IdentityLink`) : seulement un repère « déjà dans votre CRM ».

**À faire par vous sur Railway (rien n'est modifié par nous)**
1. **Clé de chiffrement** : dans le service Backend, onglet Variables, vérifier que `TOKEN_ENCRYPTION_KEY` existe. Sinon, en créer une
   (`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`) et la garder à
   l'abri : la perdre rend les mots de passe de boîtes illisibles (il faut alors reconnecter les boîtes).
2. **Volume** : ajouter un volume au service Backend monté sur `/data`, puis la variable `CRM_PRIVATE_ROOT=/data/crm_private`.
   Sans volume, les pièces jointes disparaissent à chaque déploiement.
3. **Tâches planifiées** (Cron) : `python manage.py crm_email_sync` toutes les minutes (`* * * * *`) et
   `python manage.py crm_inbox_remind` une fois par heure (`0 * * * *`). Sans la première, rien ne se lit tout seul
   (le bouton « Lire maintenant » fonctionne quand même) ; sans la seconde, pas d'alerte « sans réponse ».
4. **Essai avec une vraie boîte de test** : créer une boîte jetable (Gmail avec validation en deux étapes puis mot de passe
   d'application, `imap.gmail.com` 993, `smtp.gmail.com` 465 SSL), la connecter dans Connexions, s'envoyer un e-mail
   avec une pièce jointe PDF depuis une autre adresse, cliquer « Lire maintenant », vérifier le fil et le
   téléchargement, répondre, et vérifier la réception avec les mêmes fil et objet. Tester aussi un mauvais mot de passe
   (message clair attendu) et « Retirer ». Ne pas utiliser la boîte professionnelle d'un fournisseur pour le premier essai.
