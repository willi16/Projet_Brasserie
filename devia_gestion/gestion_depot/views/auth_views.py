# gestion_depot/views/auth_views.py
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User, Group
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.conf import settings
from django.core.paginator import Paginator
from django.http import JsonResponse, HttpResponse
from datetime import timezone
import openpyxl

from gestion_depot.models.userActionLog import UserActionLog


def _is_admin(user):
    return user.is_superuser or user.groups.filter(name='Admin').exists()


@login_required
def manage_users(request):
    # Vérifier si l'utilisateur est admin
    if not _is_admin(request.user):
        raise PermissionDenied("Vous n'êtes pas autorisé à gérer les comptes.")

    # Récupérer tous les groupes disponibles pour le filtre
    all_groups = Group.objects.all().order_by('name')

    # Filtre par groupe (via GET)
    group_filter = request.GET.get('group')
    if group_filter and group_filter != "all":
        users = User.objects.filter(groups__name=group_filter).distinct()
    else:
        users = User.objects.all()

    users = users.order_by('date_joined')

    # Pagination
    paginator = Paginator(users, 15)  # 15 utilisateurs par page
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    # Gestion des actions POST (activer/désactiver)
    if request.method == 'POST':
        user_id = request.POST.get('user_id')
        action = request.POST.get('action')
        try:
            user_id = int(user_id)
        except (TypeError, ValueError):
            messages.error(request, "Identifiant utilisateur invalide.")
            return redirect('gestion_depot:manage_users')
        if action not in {'activate', 'deactivate'}:
            messages.error(request, "Action inconnue.")
            return redirect('gestion_depot:manage_users')
        user = get_object_or_404(User, id=user_id)

        # Seul un superutilisateur peut modifier un autre superutilisateur
        if user.is_superuser and not request.user.is_superuser:
            messages.error(request, "Seul un superutilisateur peut modifier un compte superutilisateur.")
            return redirect('gestion_depot:manage_users')

        # Empêcher la désactivation du compte de l'utilisateur courant
        if user == request.user and action == 'deactivate':
            messages.error(request, "Vous ne pouvez pas désactiver votre propre compte.")
            return redirect('gestion_depot:manage_users')

        if action == 'activate':
            user.is_active = True
            user.save()
            UserActionLog.log_action(
                request.user, 'activation_compte', module='comptes',
                details=f"Activation du compte « {user.username} »",
                target_user=user, request=request,
            )
            messages.success(request, f"Le compte {user.username} a été activé.")
        elif action == 'deactivate':
            user.is_active = False
            user.save()

            # Envoyer un email à l'utilisateur désactivé (si email défini)
            if user.email:
                try:
                    send_mail(
                        subject="Votre compte a été désactivé",
                        message=f"""Bonjour {user.username},

Votre compte sur la plateforme Deiva Gestion a été désactivé par un administrateur.

Si vous pensez qu'il s'agit d'une erreur, veuillez contacter le support.

Cordialement,
L'équipe Deiva""",
                        from_email=settings.DEFAULT_FROM_EMAIL,
                        recipient_list=[user.email],
                        fail_silently=True,
                    )
                except Exception:
                    # Ne pas bloquer si l'email échoue
                    pass

            UserActionLog.log_action(
                request.user, 'désactivation_compte', module='comptes',
                details=f"Désactivation du compte « {user.username} »",
                target_user=user, request=request,
            )
            messages.success(request, f"Le compte {user.username} a été désactivé.")

        return redirect('gestion_depot:manage_users')

    context = {
        'page_obj': page_obj,
        'users': users,
        'all_groups': all_groups,
        'selected_group': group_filter,
    }
    return render(request, 'gestion_depot/manage_users.html', context)


@login_required
def edit_user_roles(request, user_id):
    if not _is_admin(request.user):
        return JsonResponse({'error': 'Non autorisé'}, status=403)

    user = get_object_or_404(User, id=user_id)
    if user.is_superuser and not request.user.is_superuser:
        raise PermissionDenied("Seul un superutilisateur peut modifier un compte superutilisateur.")
    all_groups = Group.objects.all()

    if request.method == "POST":
        # Récupérer les nouveaux rôles
        selected_groups = request.POST.getlist('groups')
        anciens_roles = ' + '.join(user.groups.values_list('name', flat=True)) or 'Aucun'
        user.groups.clear()
        groupes_valides = []
        for group_id in selected_groups:
            try:
                groupes_valides.append(Group.objects.get(pk=group_id))
            except (ValueError, TypeError, Group.DoesNotExist):
                continue
        user.groups.add(*groupes_valides)
        nouveaux_roles = ' + '.join(user.groups.values_list('name', flat=True)) or 'Aucun'
        UserActionLog.log_action(
            request.user, 'modification_rôles', module='comptes',
            details=f"Rôles de « {user.username} » modifiés : {anciens_roles} → {nouveaux_roles}",
            target_user=user, request=request,
        )
        messages.success(request, f"Rôles de {user.username} mis à jour.")
        return redirect('gestion_depot:manage_users')

    context = {
        'user': user,
        'all_groups': all_groups,
        'user_groups': user.groups.values_list('id', flat=True),
    }
    return render(request, 'gestion_depot/edit_user_roles.html', context)


@login_required
def user_logs_full(request):
    if not _is_admin(request.user):
        raise PermissionDenied("Accès refusé.")

    logs = UserActionLog.objects.select_related('performed_by', 'target_user').order_by('-timestamp')

    # Export Excel
    if request.GET.get('export') == 'excel':
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Journal d'activité"

        # En-têtes
        ws.append(['Date', 'Utilisateur', 'Module', 'Action', 'Utilisateur ciblé', 'Détails', 'Adresse IP'])

        for log in logs:
            ws.append([
                log.timestamp.strftime('%d/%m/%Y %H:%M'),
                str(log.performed_by or 'System'),
                log.module or '',
                log.action,
                log.target_user.username if log.target_user else '-',
                log.details or '',
                log.ip_address or '',
            ])

        response = HttpResponse(
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        response['Content-Disposition'] = 'attachment; filename=journal_activite_deiva.xlsx'
        wb.save(response)
        return response

    # Pagination pour la page HTML
    paginator = Paginator(logs, 25)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    context = {
        'page_obj': page_obj,
    }
    return render(request, 'gestion_depot/user_logs_full.html', context)
