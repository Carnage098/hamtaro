from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any

import discord
from aiohttp import web
from discord import app_commands
from discord.ext import commands
from jinja2 import (
    Environment,
    FileSystemLoader,
    select_autoescape,
)

from services.analytics_service import AnalyticsService
from services.bracket_export_service import (
    BracketExportService,
    FINISHED_STATUSES,
)
from services.archetype_web_routes import register_archetype_routes
from services.banlist_routes import register_banlist_routes
from services.boss_routes import register_boss_routes
from services.deck_builder_routes import register_deck_builder_routes
from services.format_routes import register_format_routes
from services.site_experience_routes import register_site_experience_routes
from services.trophy_routes import register_trophy_routes
from services.team_routes import register_team_routes
from services.tournament_schedule_service import public_schedule, weekly_schedule, registration_error


LOGGER = logging.getLogger(__name__)


GUIDE_ROLE_META: dict[str, dict[str, str]] = {
    "community": {
        "label": "Joueur",
        "icon": "👤",
        "description": "Commande accessible aux membres du serveur.",
    },
    "staff": {
        "label": "Staff",
        "icon": "🛡️",
        "description": "Commande réservée à l'organisation et aux arbitres.",
    },
    "admin": {
        "label": "Administration",
        "icon": "⚙️",
        "description": "Commande sensible de configuration ou de maintenance.",
    },
}


GUIDE_CATEGORY_META: tuple[dict[str, str], ...] = (
    {
        "slug": "getting-started",
        "title": "Premiers pas",
        "icon": "🏠",
        "description": "Découvrir Hamtaro, ouvrir l'aide et accéder au site.",
    },
    {
        "slug": "registration-decks",
        "title": "Inscriptions et decks",
        "icon": "📝",
        "description": "S'inscrire, se désinscrire et gérer les decks déclarés.",
    },
    {
        "slug": "tournaments",
        "title": "Création et gestion des tournois",
        "icon": "🏆",
        "description": "Créer, sélectionner, lancer, modifier et terminer un tournoi.",
    },
    {
        "slug": "matches-results",
        "title": "Matchs et résultats",
        "icon": "⚔️",
        "description": "Trouver un match, déclarer un score et traiter les validations.",
    },
    {
        "slug": "brackets-rounds",
        "title": "Brackets et rondes",
        "icon": "🌳",
        "description": "Consulter et administrer les tableaux à élimination directe.",
    },
    {
        "slug": "swiss",
        "title": "Rondes suisses",
        "icon": "🇨🇭",
        "description": "Pairings, résultats, classements et images des rondes suisses.",
    },
    {
        "slug": "casual",
        "title": "Matchs casuals",
        "icon": "🎮",
        "description": "Rechercher un adversaire et gérer un résultat hors tournoi.",
    },
    {
        "slug": "profiles",
        "title": "Profils et expérience joueur",
        "icon": "👤",
        "description": "Profils, succès, préférences, notifications et bibliothèque de decks.",
    },
    {
        "slug": "competition",
        "title": "Compétition, ELO et saisons",
        "icon": "📈",
        "description": "Classements par format, historique ELO et gestion des saisons.",
    },
    {
        "slug": "statistics",
        "title": "Statistiques et métagame",
        "icon": "📊",
        "description": "Statistiques de decks, comparaisons et informations sur le métagame.",
    },
    {
        "slug": "configuration",
        "title": "Configuration du serveur",
        "icon": "⚙️",
        "description": "Configurer les salons, rôles, centres de match et automatisations.",
    },
    {
        "slug": "maintenance",
        "title": "Diagnostic, réparation et historique",
        "icon": "🧰",
        "description": "Contrôler la santé du bot, réparer et annuler des actions.",
    },
    {
        "slug": "graphics",
        "title": "Images et affichages",
        "icon": "🖼️",
        "description": "Prévisualisations et rendus graphiques spéciaux.",
    },
    {
        "slug": "community",
        "title": "Communauté et événements",
        "icon": "📢",
        "description": "Sondages, matchs vedettes, annonces et outils communautaires.",
    },
    {
        "slug": "advanced",
        "title": "Outils avancés de tournoi",
        "icon": "🧩",
        "description": "Modèles, listes d'attente, arbitrage et fonctions avancées.",
    },
    {
        "slug": "other",
        "title": "Autres commandes",
        "icon": "🐹",
        "description": "Commandes qui ne correspondent pas encore à une catégorie dédiée.",
    },
)


def _truthy(value: str | None, default: bool = True) -> bool:
    if value is None:
        return default

    return value.strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
        "disabled",
    }


class PublicWebsiteCog(commands.Cog):
    """
    Site vitrine Hamtaro lancé dans le même processus que le bot.

    Cette solution garde le même accès SQLite et le même moteur d'image.
    Elle n'ajoute aucune administration web.
    """

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.service = BracketExportService(bot)
        self.analytics = AnalyticsService()

        project_root = Path(__file__).resolve().parent.parent
        self.web_directory = project_root / "web"
        self.template_directory = self.web_directory / "templates"
        self.static_directory = self.web_directory / "static"

        self.jinja = Environment(
            loader=FileSystemLoader(str(self.template_directory)),
            autoescape=select_autoescape(("html", "xml")),
            enable_async=False,
        )

        self.runner: web.AppRunner | None = None
        self.site: web.TCPSite | None = None
        self.application: web.Application | None = None

    async def cog_load(self) -> None:
        if not _truthy(os.getenv("WEBSITE_ENABLED"), default=True):
            LOGGER.info("Site public Hamtaro désactivé.")
            return

        await self._start_server()

    def cog_unload(self) -> None:
        if self.runner is not None:
            asyncio.create_task(self._stop_server())

    # ==========================================================
    # SERVEUR
    # ==========================================================

    async def _start_server(self) -> None:
        if self.runner is not None:
            return

        application = web.Application(
            client_max_size=6 * 1024 * 1024,
            middlewares=[
                self._security_headers_middleware,
                self._error_middleware,
            ]
        )

        application.router.add_get("/", self.home_page)
        application.router.add_get("/tournaments", self.index_page)
        application.router.add_get(
            r"/tournaments/{tournament_id:\d+}",
            self.tournament_page,
        )
        application.router.add_get(
            r"/api/tournaments/{tournament_id:\d+}/bracket.png",
            self.bracket_image,
        )
        application.router.add_get(
            r"/api/tournaments/{tournament_id:\d+}/version.json",
            self.bracket_version,
        )
        application.router.add_get("/profiles", self.profiles_page)
        application.router.add_get(
            "/participants",
            self.participants_page,
        )
        application.router.add_get("/club", self.club_page)
        application.router.add_get("/espace-decks", self.deck_hub_page)
        application.router.add_get("/guide", self.guide_page)
        application.router.add_get("/results", self.results_page)
        application.router.add_get("/archives", self.archives_page)
        application.router.add_get("/health", self.health_page)

        # Routes enrichies : matchs, compétition, saisons, profils,
        # decks et recherche. Cette fonction enregistre aussi /players.
        register_site_experience_routes(
            application,
            self,
        )

        # Méta & Archétypes : page publique, fiches détaillées et API.
        register_archetype_routes(
            application,
            self,
        )
        LOGGER.info(
            "Routes Méta/Archétypes enregistrées : "
            "/archetypes, /archetypes/<slug>, /api/archetypes"
        )

        # Trophées : galerie publique, fiches HT-xxx et API joueur.
        register_trophy_routes(
            application,
            self,
        )
        LOGGER.info(
            "Routes Trophées enregistrées : "
            "/trophies, /trophies/<trophy_id>, /api/trophies, "
            "/api/players/<discord_id>/trophies"
        )

        # Banlists : page publique, API et synchronisation périodique.
        register_banlist_routes(
            application,
            self,
        )
        register_deck_builder_routes(application, self)
        register_team_routes(application, self)
        register_boss_routes(application, self)
        LOGGER.info(
            "Routes Équipes 2v2 enregistrées : /equipes, /api/equipes"
        )
        application.router.add_get("/favicon.ico", self.favicon)
        # Pages publiques des formats communautaires actifs.
        register_format_routes(application, self)

        if self.static_directory.exists():
            application.router.add_static(
                "/static/",
                path=str(self.static_directory),
                name="static",
            )

        runner = web.AppRunner(
            application,
            access_log=LOGGER,
        )
        await runner.setup()

        host = os.getenv("WEBSITE_HOST", "0.0.0.0")
        try:
            port = int(os.getenv("PORT", "8080"))
        except ValueError:
            port = 8080

        site = web.TCPSite(
            runner,
            host=host,
            port=port,
        )

        try:
            await site.start()
        except Exception:
            await runner.cleanup()
            LOGGER.exception(
                "Impossible de lancer le site public Hamtaro "
                "sur %s:%s.",
                host,
                port,
            )
            raise

        self.application = application
        self.runner = runner
        self.site = site

        LOGGER.info(
            "Site public Hamtaro lancé sur %s:%s.",
            host,
            port,
        )

    async def _stop_server(self) -> None:
        runner = self.runner
        self.runner = None
        self.site = None
        self.application = None

        if runner is not None:
            await runner.cleanup()

    # ==========================================================
    # MIDDLEWARES
    # ==========================================================

    @web.middleware
    async def _security_headers_middleware(
        self,
        request: web.Request,
        handler,
    ) -> web.StreamResponse:
        response = await handler(request)

        response.headers.setdefault(
            "X-Content-Type-Options",
            "nosniff",
        )
        response.headers.setdefault(
            "X-Frame-Options",
            "SAMEORIGIN",
        )
        response.headers.setdefault(
            "Referrer-Policy",
            "strict-origin-when-cross-origin",
        )
        response.headers.setdefault(
            "Permissions-Policy",
            "camera=(), microphone=(), geolocation=()",
        )

        return response

    @web.middleware
    async def _error_middleware(
        self,
        request: web.Request,
        handler,
    ) -> web.StreamResponse:
        try:
            return await handler(request)

        except web.HTTPException as error:
            if error.status == 404:
                return self.render(
                    "error.html",
                    request=request,
                    status=404,
                    title="Page introuvable",
                    message="Cette page ou ce tournoi n'existe pas.",
                    status_code=404,
                )
            raise

        except ValueError as error:
            return self.render(
                "error.html",
                request=request,
                status=404,
                title="Élément introuvable",
                message=str(error),
                status_code=404,
            )

        except Exception:
            LOGGER.exception(
                "Erreur non gérée sur le site Hamtaro : %s",
                request.path,
            )
            return self.render(
                "error.html",
                request=request,
                status=500,
                title="Erreur du site",
                message=(
                    "Le site n'a pas pu afficher cette page. "
                    "Le bot Discord continue de fonctionner."
                ),
                status_code=500,
            )

    # ==========================================================
    # RENDU
    # ==========================================================

    def render(
        self,
        template_name: str,
        *,
        request: web.Request,
        status_code: int = 200,
        **context: Any,
    ) -> web.Response:
        template = self.jinja.get_template(template_name)

        website_url = os.getenv(
            "WEBSITE_BASE_URL",
            "",
        ).rstrip("/")

        social_links = {
            "youtube": os.getenv(
                "JJET_YOUTUBE_URL",
                "https://www.youtube.com/@jjetgames2869",
            ).strip(),
            "twitch": os.getenv(
                "JJET_TWITCH_URL",
                "https://www.twitch.tv/jjetgames",
            ).strip(),
            "tiktok": os.getenv(
                "JJET_TIKTOK_URL",
                "https://www.tiktok.com/@jjetgames",
            ).strip(),
            "discord": os.getenv(
                "JJET_DISCORD_URL",
                "https://discord.gg/ZGUhg8yTZC",
            ).strip(),
            "x": os.getenv(
                "JJET_X_URL",
                "https://x.com/jjetgames?s=21&t=lZrZN0RjrW7lPWv3CWFipQ",
            ).strip(),
            "instagram": os.getenv(
                "JJET_INSTAGRAM_URL",
                "https://www.instagram.com/jjettgames/",
            ).strip(),
        }

        bot_avatar_url = ""

        if self.bot.user is not None:
            try:
                bot_avatar_url = self.bot.user.display_avatar.replace(
                    size=256,
                    static_format="png",
                ).url
            except Exception:
                bot_avatar_url = self.bot.user.display_avatar.url

        html = template.render(
            request=request,
            website_url=website_url,
            social_links=social_links,
            bot_avatar_url=bot_avatar_url,
            **context,
        )

        return web.Response(
            text=html,
            content_type="text/html",
            charset="utf-8",
            status=status_code,
            headers={
                "Cache-Control": "no-store",
            },
        )

    @staticmethod
    def _status(value: Any) -> str:
        return str(value or "").lower().strip()

    # ==========================================================
    # GUIDE ET CATALOGUE DES COMMANDES
    # ==========================================================

    @staticmethod
    def _guide_role(command_name: str) -> str:
        """
        Classement indicatif pour la documentation du site.

        Les contrôles de permissions définis dans les cogs Discord
        restent toujours prioritaires.
        """
        raw_name = command_name.lower().strip()
        normalized = raw_name.replace(" ", "_")
        parts = raw_name.split()
        root = parts[0] if parts else normalized
        subcommand = parts[-1] if len(parts) > 1 else ""

        admin_keywords = {
            "admin",
            "repair",
            "undo",
            "delete",
            "remove",
            "force",
            "staff_logs",
            "configuration",
            "settings",
            "setup",
            "reset",
            "purge",
            "doctor",
            "cleanup",
            "audit",
            "self_test",
            "system_health",
        }
        staff_exact = {
            "create_tournament",
            "start_tournament",
            "cancel_tournament",
            "end_tournament",
            "change_tournament_format",
            "export_tournament",
            "tournament_context_set",
            "tournament_context_clear",
            "approve_result",
            "reject_result",
            "pending_results",
            "admin_win",
            "special_result",
            "publish_matches",
            "generate_next_round",
            "pause_tournament",
            "resume_tournament",
            "graphics_preview",
            "final_bracket",
            "bracket_full",
            "result_setup",
            "match_center_setup",
            "match_center_repair",
            "progression_setup",
            "progression_status",
        }
        staff_keywords = {
            "approve",
            "reject",
            "pending",
            "validate",
            "validation",
            "moderation",
            "manage",
        }

        if root == "competitive":
            if subcommand in {
                "sync",
                "rebuild",
                "season_create",
                "season_close",
            }:
                return "admin"
            return "community"

        if root == "setup_plus":
            return "admin"

        if root == "duelist" and subcommand == "deck_lock":
            return "staff"

        if root == "community_poll":
            return "community" if subcommand == "results" else "staff"

        if root == "tourney_plus":
            community_subcommands = {
                "info",
                "recap",
                "waitlist_join",
                "waitlist_leave",
                "judge_call",
                "match_issue",
                "feature_status",
                "swiss_tiebreakers",
            }
            if subcommand in community_subcommands:
                return "community"
            if subcommand in {"secure_history", "secure_revert", "staff_panel"}:
                return "admin"
            return "staff"

        if normalized.startswith("swiss_"):
            staff_swiss = {
                "swiss_start",
                "swiss_next",
                "swiss_reset",
                "swiss_pair",
                "swiss_preview",
            }
            if normalized in staff_swiss:
                return "staff"

        if normalized in staff_exact:
            return "staff"

        if any(keyword in normalized for keyword in admin_keywords):
            return "admin"

        if any(keyword in normalized for keyword in staff_keywords):
            return "staff"

        return "community"

    @staticmethod
    def _guide_category(command_name: str) -> str:
        """Range une commande dans une catégorie fonctionnelle du guide."""
        normalized = command_name.lower().strip().replace(" ", "_")
        parts = command_name.lower().strip().split()
        root = parts[0] if parts else normalized
        subcommand = parts[-1] if len(parts) > 1 else ""

        getting_started = {
            "help",
            "hamtaro",
            "hamtaro_site",
            "rules",
        }
        registration_decks = {
            "register",
            "unregister",
            "deck",
            "players",
            "admin_add_player",
            "add_player",
            "remove_player",
            "admin_change_deck",
        }
        tournaments = {
            "create_tournament",
            "tournament",
            "tournament_list",
            "start_tournament",
            "cancel_tournament",
            "end_tournament",
            "change_tournament_format",
            "tournament_status",
            "tournament_context",
            "tournament_context_set",
            "tournament_context_clear",
            "export_tournament",
            "pause_tournament",
            "resume_tournament",
        }
        matches_results = {
            "nextmatch",
            "matches",
            "match_center",
            "match_history",
            "result",
            "report_result",
            "pending_results",
            "approve_result",
            "reject_result",
            "admin_win",
            "special_result",
            "publish_matches",
            "result_status",
        }
        brackets_rounds = {
            "bracket",
            "bracket_full",
            "round",
            "round_show",
            "finale",
            "final_bracket",
            "winner",
            "generate_next_round",
            "admin_reset_bracket",
            "admin_regenerate_bracket",
            "admin_sync_round",
        }
        casual = {
            "casual",
            "cancel_casual",
            "result_casual",
        }
        profiles = {
            "profile",
        }
        statistics = {
            "deck_stats",
            "meta",
            "coinflip",
            "dice",
        }
        configuration = {
            "result_setup",
            "match_center_setup",
            "match_center_repair",
            "progression_setup",
            "progression_status",
            "staff_logs_setup",
            "staff_logs_channel",
            "staff_logs_disable",
        }
        maintenance = {
            "repair_tournament",
            "undo_history",
            "undo_tournament_action",
            "tournament_check",
            "system_health",
            "admin_health",
            "hamtaro_doctor",
            "hamtaro_self_test",
            "hamtaro_cleanup",
            "audit_history",
            "staff_logs_history",
            "staff_log",
        }
        graphics = {
            "graphics_preview",
        }

        if root == "competitive":
            return "competition"
        if root == "casual_result" or normalized in casual:
            return "casual"
        if root == "duelist" or normalized in profiles:
            return "profiles"
        if root == "setup_plus" or normalized in configuration:
            return "configuration"
        if root == "community_poll":
            return "community"
        if root == "swiss" or normalized.startswith("swiss_"):
            return "swiss"

        if root == "tourney_plus":
            if subcommand in {"swiss_pair", "swiss_tiebreakers"}:
                return "swiss"
            if subcommand.startswith("feature_") or subcommand.startswith("schedule_"):
                return "community"
            if subcommand.startswith("judge_") or subcommand == "match_issue":
                return "matches-results"
            if subcommand in {"staff_panel", "secure_history", "secure_revert"}:
                return "maintenance"
            return "advanced"

        if normalized in getting_started:
            return "getting-started"
        if normalized in registration_decks:
            return "registration-decks"
        if normalized in tournaments:
            return "tournaments"
        if normalized in matches_results:
            return "matches-results"
        if normalized in brackets_rounds:
            return "brackets-rounds"
        if normalized in statistics:
            return "statistics"
        if normalized in maintenance:
            return "maintenance"
        if normalized in graphics:
            return "graphics"

        if "deck" in normalized and "deck_stats" not in normalized:
            return "registration-decks"
        if any(word in normalized for word in ("result", "match", "approve", "reject")):
            return "matches-results"
        if any(word in normalized for word in ("bracket", "round", "finale", "winner")):
            return "brackets-rounds"
        if any(word in normalized for word in ("setup", "configuration", "settings")):
            return "configuration"
        if any(word in normalized for word in ("repair", "undo", "health", "audit", "cleanup")):
            return "maintenance"
        if any(word in normalized for word in ("poll", "feature", "schedule", "community")):
            return "community"

        return "other"

    @staticmethod
    def _parameter_syntax(parameter: Any) -> str:
        name = str(
            getattr(parameter, "display_name", None)
            or getattr(parameter, "name", "option")
        )

        required = bool(getattr(parameter, "required", False))

        if required:
            return f"<{name}>"

        return f"[{name}]"

    @classmethod
    def _command_entry(
        cls,
        command: Any,
        qualified_name: str,
    ) -> dict[str, Any]:
        parameters = list(
            getattr(command, "parameters", None)
            or []
        )

        syntax_parts = [
            cls._parameter_syntax(parameter)
            for parameter in parameters
        ]

        syntax = "/" + qualified_name
        if syntax_parts:
            syntax += " " + " ".join(syntax_parts)

        options: list[dict[str, Any]] = []
        for parameter in parameters:
            option_name = str(
                getattr(parameter, "display_name", None)
                or getattr(parameter, "name", "option")
            )

            option_description = str(
                getattr(parameter, "description", "")
                or "Option de la commande."
            )

            options.append(
                {
                    "name": option_name,
                    "description": option_description,
                    "required": bool(
                        getattr(parameter, "required", False)
                    ),
                }
            )

        description = str(
            getattr(command, "description", "")
            or "Commande Hamtaro sans description détaillée."
        )

        role = cls._guide_role(qualified_name)
        category = cls._guide_category(qualified_name)

        return {
            "name": qualified_name,
            "slash_name": "/" + qualified_name,
            "syntax": syntax,
            "description": description,
            "role": role,
            "category": category,
            "options": options,
            "search_text": " ".join(
                [
                    qualified_name,
                    syntax,
                    description,
                    role,
                    category,
                    *[
                        (
                            f"{option['name']} "
                            f"{option['description']}"
                        )
                        for option in options
                    ],
                ]
            ).lower(),
        }

    @classmethod
    def _flatten_app_command(
        cls,
        command: Any,
        *,
        prefix: str = "",
    ) -> list[dict[str, Any]]:
        command_name = str(getattr(command, "name", "") or "")
        qualified_name = " ".join(
            part
            for part in (prefix, command_name)
            if part
        ).strip()

        children = list(
            getattr(command, "commands", None)
            or []
        )

        if children:
            entries: list[dict[str, Any]] = []

            for child in children:
                entries.extend(
                    cls._flatten_app_command(
                        child,
                        prefix=qualified_name,
                    )
                )

            return entries

        if not qualified_name:
            return []

        return [
            cls._command_entry(
                command,
                qualified_name,
            )
        ]

    def _build_command_catalog(
        self,
    ) -> dict[str, list[dict[str, Any]]]:
        catalog: dict[str, list[dict[str, Any]]] = {
            item["slug"]: []
            for item in GUIDE_CATEGORY_META
        }

        seen: set[str] = set()
        commands = list(self.bot.tree.get_commands())

        guild_id = self._public_guild_id()
        if guild_id is not None:
            try:
                guild_commands = self.bot.tree.get_commands(
                    guild=discord.Object(id=int(guild_id))
                )
                commands.extend(guild_commands)
            except (TypeError, ValueError):
                pass

        for command in commands:
            for entry in self._flatten_app_command(command):
                name = entry["name"]

                if name in seen:
                    continue

                seen.add(name)
                category = entry.get("category") or "other"
                catalog.setdefault(category, []).append(entry)

        for category_entries in catalog.values():
            category_entries.sort(
                key=lambda entry: entry["name"].lower()
            )

        return catalog

    # ==========================================================
    # PAGES
    # ==========================================================

    async def home_page(
        self,
        request: web.Request,
    ) -> web.Response:
        tournaments = await self.service.list_tournaments(limit=200, include_cancelled=True)

        open_statuses = {
            "registration",
            "registrations",
            "open",
            "waiting",
        }

        current_statuses = {
            "active",
            "started",
            "running",
            "in_progress",
            "playing",
            "swiss",
        }

        open_tournaments = [
            item
            for item in tournaments
            if self._status(item.get("status")) in open_statuses
            and not registration_error(item.get("scheduled_slot_id"))
        ]

        current_tournaments = [
            item
            for item in tournaments
            if self._status(item.get("status")) in current_statuses
        ]

        archived_tournaments = [
            item
            for item in tournaments
            if self._status(item.get("status")) in FINISHED_STATUSES
        ]

        home_stats = {
            "open": len(open_tournaments),
            "active": len(current_tournaments),
            "archived": len(archived_tournaments),
        }

        upcoming = public_schedule(tournaments, upcoming_only=True)
        featured_slot = min(
            (
                slot
                for month in upcoming["months"]
                for slot in month["slots"]
                if slot["status_label"] == "Inscriptions ouvertes"
            ),
            key=lambda slot: (slot["date"], slot["start"]),
            default=None,
        )

        return self.render(
            "home.html",
            request=request,
            home_stats=home_stats,
            weekly_program=weekly_schedule(tournaments),
            featured_slot=featured_slot,
            current_tournaments=current_tournaments,
        )

    async def club_page(self, request: web.Request) -> web.Response:
        tournaments = await self.service.list_tournaments(limit=200, include_cancelled=True)
        return self.render(
            "club.html", request=request, weekly_program=weekly_schedule(tournaments),
        )

    async def deck_hub_page(self, request: web.Request) -> web.Response:
        return self.render("deck_hub.html", request=request)

    async def index_page(
        self,
        request: web.Request,
    ) -> web.Response:
        tournaments = await self.service.list_tournaments(limit=200, include_cancelled=True)

        open_statuses = {
            "registration",
            "registrations",
            "open",
            "waiting",
        }

        current_statuses = {
            "active",
            "started",
            "running",
            "in_progress",
            "playing",
            "swiss",
        }

        open_tournaments = [
            item
            for item in tournaments
            if self._status(item.get("status")) in open_statuses
            and not registration_error(item.get("scheduled_slot_id"))
        ]

        current_tournaments = [
            item
            for item in tournaments
            if self._status(item.get("status")) in current_statuses
        ]

        recent_archives = [
            item
            for item in tournaments
            if self._status(item.get("status")) in FINISHED_STATUSES
        ][:8]

        schedule = public_schedule(tournaments, upcoming_only=True)

        return self.render(
            "index.html",
            request=request,
            schedule=schedule,
            weekly_program=weekly_schedule(tournaments),
            open_tournaments=open_tournaments,
            current_tournaments=current_tournaments,
            recent_archives=recent_archives,
        )

    async def tournament_page(
        self,
        request: web.Request,
    ) -> web.Response:
        tournament_id = int(request.match_info["tournament_id"])
        tournament = await self.service.get_tournament_page_data(
            tournament_id
        )

        bracket_version: str | None = None
        bracket_error: str | None = None

        try:
            bracket_version = await self.service.get_version(
                tournament_id
            )
        except ValueError as error:
            bracket_error = str(error)

        return self.render(
            "tournament.html",
            request=request,
            tournament=tournament,
            bracket_version=bracket_version,
            bracket_error=bracket_error,
        )

    async def guide_page(
        self,
        request: web.Request,
    ) -> web.Response:
        command_catalog = self._build_command_catalog()

        command_count = sum(
            len(commands)
            for commands in command_catalog.values()
        )

        role_counts = {
            role: 0
            for role in GUIDE_ROLE_META
        }
        for commands in command_catalog.values():
            for command in commands:
                role = str(command.get("role") or "community")
                role_counts[role] = role_counts.get(role, 0) + 1

        guide_categories = []
        for metadata in GUIDE_CATEGORY_META:
            slug = metadata["slug"]
            commands = command_catalog.get(slug, [])
            if not commands:
                continue

            guide_categories.append(
                {
                    **metadata,
                    "commands": commands,
                    "count": len(commands),
                }
            )

        return self.render(
            "guide.html",
            request=request,
            guide_categories=guide_categories,
            command_count=command_count,
            role_counts=role_counts,
            role_meta=GUIDE_ROLE_META,
            category_count=len(guide_categories),
        )
    async def results_page(
        self,
        request: web.Request,
    ) -> web.Response:
        results = await self.service.list_recent_results(limit=150)

        return self.render(
            "results.html",
            request=request,
            results=results,
        )

    async def decks_page(
        self,
        request: web.Request,
    ) -> web.Response:
        decks = await self.service.list_deck_statistics(limit=150)

        return self.render(
            "decks.html",
            request=request,
            decks=decks,
        )

    async def archives_page(
        self,
        request: web.Request,
    ) -> web.Response:
        tournaments = await self.service.list_archives(limit=150)

        return self.render(
            "archives.html",
            request=request,
            tournaments=tournaments,
        )

    def _public_guild_id(self) -> str | None:
        configured = (
            os.getenv("PUBLIC_GUILD_ID")
            or os.getenv("GUILD_ID")
            or ""
        ).strip()

        if configured.isdigit():
            return configured

        if self.bot.guilds:
            return str(self.bot.guilds[0].id)

        return None

    async def _public_member(
        self,
        guild_id: str,
        discord_id: str,
    ) -> discord.Member | None:
        try:
            guild = self.bot.get_guild(int(guild_id))
            member_id = int(discord_id)
        except (TypeError, ValueError):
            return None

        if guild is None:
            return None

        member = guild.get_member(member_id)
        if member is not None:
            return member

        try:
            return await guild.fetch_member(member_id)
        except (
            discord.NotFound,
            discord.Forbidden,
            discord.HTTPException,
        ):
            return None

    @staticmethod
    def _profile_matches(
        matches: list[dict[str, Any]],
        player_id: str,
    ) -> list[dict[str, Any]]:
        prepared: list[dict[str, Any]] = []

        for raw_match in matches:
            match = dict(raw_match)
            player1_id = str(match.get("player1_id") or "")
            player2_id = str(match.get("player2_id") or "")

            if player1_id == player_id:
                opponent_name = match.get("player2_name") or "BYE"
            elif player2_id == player_id:
                opponent_name = match.get("player1_name") or "BYE"
            else:
                opponent_name = "Adversaire inconnu"

            is_bye = int(match.get("is_bye") or 0) == 1
            is_double_loss = int(match.get("is_double_loss") or 0) == 1
            winner_id = str(match.get("winner_id") or "")

            if is_bye:
                result_code = "BYE"
                result_label = "BYE"
            elif is_double_loss:
                result_code = "DL"
                result_label = "Double Loss"
            elif winner_id == player_id:
                result_code = "W"
                result_label = "Victoire"
            elif winner_id:
                result_code = "L"
                result_label = "Défaite"
            else:
                result_code = "N"
                result_label = "Non déterminé"

            score_text = str(match.get("score_text") or "").strip()
            if not score_text:
                score_text = (
                    f"{int(match.get('player1_score') or 0)}"
                    f"-{int(match.get('player2_score') or 0)}"
                )

            if match.get("match_kind") == "swiss":
                round_label = (
                    f"Ronde {match.get('round_number') or '?'}"
                    f" · Table {match.get('table_number') or '?'}"
                )
            else:
                round_label = (
                    f"Round {match.get('round_number') or '?'}"
                    f" · Match {match.get('table_number') or '?'}"
                )

            match.update(
                {
                    "opponent_name": opponent_name,
                    "result_code": result_code,
                    "result_label": result_label,
                    "score_display": score_text,
                    "round_label": round_label,
                }
            )
            prepared.append(match)

        return prepared

    @staticmethod
    def _participant_date(value: Any) -> str:
        if value in (None, ""):
            return "Aucune date"

        raw = str(value).strip()
        date_part = raw[:10]

        pieces = date_part.split("-")
        if len(pieces) == 3 and all(pieces):
            return f"{pieces[2]}/{pieces[1]}/{pieces[0]}"

        return date_part or "Aucune date"

    async def _list_public_participants(
        self,
    ) -> list[dict[str, Any]]:
        rows = await self.service._safe_fetchall(
            """
            SELECT
                r.discord_id,

                COALESCE(
                    (
                        SELECT NULLIF(TRIM(r2.username), '')
                        FROM registrations r2
                        WHERE r2.discord_id = r.discord_id
                          AND r2.username IS NOT NULL
                          AND TRIM(r2.username) != ''
                        ORDER BY
                            COALESCE(r2.registered_at, '') DESC,
                            r2.tournament_id DESC
                        LIMIT 1
                    ),
                    'Joueur Hamtaro'
                ) AS username,

                COUNT(DISTINCT r.tournament_id)
                    AS tournaments_played,

                COUNT(*) AS registrations_count,

                SUM(
                    CASE
                        WHEN r.final_rank = 1 THEN 1
                        ELSE 0
                    END
                ) AS tournament_wins,

                SUM(
                    CASE
                        WHEN r.final_rank IS NOT NULL
                         AND r.final_rank <= 4 THEN 1
                        ELSE 0
                    END
                ) AS top_four,

                MAX(r.registered_at) AS last_participation,

                (
                    SELECT NULLIF(TRIM(r2.deck), '')
                    FROM registrations r2
                    WHERE r2.discord_id = r.discord_id
                      AND r2.deck IS NOT NULL
                      AND TRIM(r2.deck) != ''
                    ORDER BY
                        COALESCE(r2.registered_at, '') DESC,
                        r2.tournament_id DESC
                    LIMIT 1
                ) AS latest_deck,

                (
                    SELECT t2.name
                    FROM registrations r2
                    JOIN tournaments t2
                      ON t2.id = r2.tournament_id
                    WHERE r2.discord_id = r.discord_id
                      AND LOWER(
                          COALESCE(t2.status, '')
                      ) != 'cancelled'
                    ORDER BY
                        COALESCE(r2.registered_at, '') DESC,
                        r2.tournament_id DESC
                    LIMIT 1
                ) AS latest_tournament

            FROM registrations r
            JOIN tournaments t
              ON t.id = r.tournament_id

            WHERE LOWER(
                COALESCE(t.status, '')
            ) != 'cancelled'

            GROUP BY r.discord_id

            ORDER BY
                tournaments_played DESC,
                last_participation DESC,
                username ASC

            LIMIT 500
            """
        )

        guild = None
        guild_id = self._public_guild_id()

        if guild_id is not None:
            try:
                guild = self.bot.get_guild(int(guild_id))
            except (TypeError, ValueError):
                guild = None

        participants: list[dict[str, Any]] = []

        for row in rows:
            participant = dict(row)

            discord_id = str(
                participant.get("discord_id")
                or ""
            )

            username = str(
                participant.get("username")
                or "Joueur Hamtaro"
            )

            participant["discord_id"] = discord_id
            participant["username"] = username
            participant["display_name"] = username
            participant["avatar_url"] = ""

            for numeric_field in (
                "tournaments_played",
                "registrations_count",
                "tournament_wins",
                "top_four",
            ):
                try:
                    participant[numeric_field] = int(
                        participant.get(numeric_field)
                        or 0
                    )
                except (TypeError, ValueError):
                    participant[numeric_field] = 0

            participant["latest_deck"] = (
                str(participant.get("latest_deck") or "")
                or "Non renseigné"
            )

            participant["latest_tournament"] = (
                str(
                    participant.get("latest_tournament")
                    or ""
                )
                or "Aucun tournoi"
            )

            participant["last_participation_display"] = (
                self._participant_date(
                    participant.get("last_participation")
                )
            )

            if guild is not None and discord_id.isdigit():
                member = guild.get_member(int(discord_id))

                if member is not None:
                    participant["display_name"] = (
                        member.display_name
                    )
                    participant["username"] = member.name

                    try:
                        participant["avatar_url"] = (
                            member.display_avatar.replace(
                                size=256,
                                static_format="png",
                            ).url
                        )
                    except Exception:
                        participant["avatar_url"] = (
                            member.display_avatar.url
                        )

            participant["search_text"] = " ".join(
                [
                    participant["display_name"],
                    participant["username"],
                    participant["latest_deck"],
                    participant["latest_tournament"],
                    discord_id,
                ]
            ).lower()

            participants.append(participant)

        return participants

    async def participants_page(
        self,
        request: web.Request,
    ) -> web.Response:
        participants = await self._list_public_participants()

        raw_threshold = os.getenv(
            "REGULAR_PARTICIPANT_MIN_TOURNAMENTS",
            "3",
        )

        try:
            regular_threshold = max(
                2,
                min(50, int(raw_threshold)),
            )
        except (TypeError, ValueError):
            regular_threshold = 3

        regular_participants = [
            participant
            for participant in participants
            if (
                participant["tournaments_played"]
                >= regular_threshold
            )
        ]

        total_registrations = sum(
            participant["registrations_count"]
            for participant in participants
        )

        total_titles = sum(
            participant["tournament_wins"]
            for participant in participants
        )

        participant_stats = {
            "participants": len(participants),
            "regulars": len(regular_participants),
            "registrations": total_registrations,
            "titles": total_titles,
        }

        return self.render(
            "participants.html",
            request=request,
            participants=participants,
            regular_participants=regular_participants,
            regular_threshold=regular_threshold,
            participant_stats=participant_stats,
        )

    async def profiles_page(
        self,
        request: web.Request,
    ) -> web.Response:
        discord_id = str(
            request.query.get("discord_id") or ""
        ).strip()

        if discord_id:
            if not discord_id.isdigit():
                return self.render(
                    "profiles.html",
                    request=request,
                    error=(
                        "L'identifiant Discord doit contenir "
                        "uniquement des chiffres."
                    ),
                )

            raise web.HTTPFound(f"/players/{discord_id}")

        return self.render(
            "profiles.html",
            request=request,
            error=None,
        )

    async def player_page(
        self,
        request: web.Request,
    ) -> web.Response:
        discord_id = request.match_info["discord_id"]
        guild_id = self._public_guild_id()

        if guild_id is None:
            raise ValueError(
                "Aucun serveur Discord public n'est configuré. "
                "Ajoute PUBLIC_GUILD_ID dans Railway."
            )

        member = await self._public_member(
            guild_id,
            discord_id,
        )

        fallback_name = (
            member.display_name
            if member is not None
            else f"Joueur {discord_id}"
        )

        summary, matches, decks = (
            await self.analytics.get_player_profile(
                guild_id=guild_id,
                player_id=discord_id,
                fallback_name=fallback_name,
            )
        )

        avatar_url = summary.avatar_url
        if member is not None:
            avatar_url = member.display_avatar.replace(
                size=256,
                static_format="png",
            ).url

        display_name = summary.display_name or fallback_name
        username = summary.username or fallback_name

        prepared_matches = self._profile_matches(
            matches,
            discord_id,
        )

        return self.render(
            "player.html",
            request=request,
            player_id=discord_id,
            display_name=display_name,
            username=username,
            avatar_url=avatar_url,
            summary=summary,
            matches=prepared_matches,
            decks=decks,
            profile_scope="Tous les tournois du serveur",
        )

    # ==========================================================
    # API
    # ==========================================================

    async def bracket_image(
        self,
        request: web.Request,
    ) -> web.StreamResponse:
        tournament_id = int(request.match_info["tournament_id"])

        image_path, signature = await self.service.get_or_generate(
            tournament_id
        )

        response = web.FileResponse(
            path=image_path,
            headers={
                "Cache-Control": "public, max-age=30, must-revalidate",
                "ETag": f'"{signature}"',
                "Content-Disposition": (
                    f'inline; filename="hamtaro_bracket_{tournament_id}.png"'
                ),
            },
        )
        response.content_type = "image/png"
        return response

    async def bracket_version(
        self,
        request: web.Request,
    ) -> web.Response:
        tournament_id = int(request.match_info["tournament_id"])
        signature = await self.service.get_version(tournament_id)

        return web.json_response(
            {
                "tournament_id": tournament_id,
                "version": signature,
            },
            headers={
                "Cache-Control": "no-store",
            },
        )

    async def health_page(
        self,
        request: web.Request,
    ) -> web.Response:
        return web.json_response(
            {
                "status": "ok",
                "service": "hamtaro-public-website",
                "bot_ready": self.bot.is_ready(),
            },
            headers={
                "Cache-Control": "no-store",
            },
        )

    async def favicon(
        self,
        request: web.Request,
    ) -> web.Response:
        return web.Response(status=204)

    # ==========================================================
    # COMMANDE DISCORD
    # ==========================================================

    @app_commands.command(
        name="hamtaro_site",
        description="Afficher le lien du site public Hamtaro",
    )
    async def hamtaro_site(
        self,
        interaction: discord.Interaction,
    ) -> None:
        # Cette commande ne fait aucun traitement long :
        # elle répond directement au lieu de faire defer + followup.
        delay_seconds = max(
            0.0,
            (
                discord.utils.utcnow()
                - interaction.created_at
            ).total_seconds(),
        )

        if delay_seconds >= 2.0:
            LOGGER.warning(
                (
                    "/hamtaro_site reçue avec %.2f seconde(s) "
                    "de retard. Une autre tâche bloque peut-être "
                    "la boucle asyncio."
                ),
                delay_seconds,
            )

        website_url = os.getenv(
            "WEBSITE_BASE_URL",
            "",
        ).strip().rstrip("/")

        try:
            if not website_url:
                await interaction.response.send_message(
                    (
                        "❌ Le site est activé, mais "
                        "`WEBSITE_BASE_URL` n'est pas encore "
                        "configurée dans Railway."
                    ),
                    ephemeral=False,
                )
                return

            embed = discord.Embed(
                title="🌐 Site public Hamtaro",
                description=(
                    "Consulte les tournois, les résultats, "
                    "les archives et les brackets officiels."
                ),
                url=website_url,
                colour=discord.Colour.gold(),
            )

            embed.add_field(
                name="Lien du site",
                value=(
                    f"[Ouvrir le site Hamtaro]"
                    f"({website_url})"
                ),
                inline=False,
            )

            view = discord.ui.View()
            view.add_item(
                discord.ui.Button(
                    label="Ouvrir le site",
                    url=website_url,
                    emoji="🌐",
                )
            )

            await interaction.response.send_message(
                embed=embed,
                view=view,
                ephemeral=False,
            )

        except discord.NotFound as error:
            if error.code == 10062:
                LOGGER.warning(
                    (
                        "Interaction /hamtaro_site expirée avant "
                        "la réponse : id=%s retard=%.2fs code=%s"
                    ),
                    interaction.id,
                    delay_seconds,
                    error.code,
                )
                return

            raise

        except discord.InteractionResponded:
            # Sécurité en cas de réponse déjà envoyée par un autre
            # gestionnaire : on utilise alors un followup.
            await interaction.followup.send(
                (
                    f"🌐 Site public Hamtaro : "
                    f"{website_url}"
                ),
                ephemeral=False,
            )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PublicWebsiteCog(bot))
