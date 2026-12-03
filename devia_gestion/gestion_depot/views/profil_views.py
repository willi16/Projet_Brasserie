# gestion_depot/views/profil_views.py
from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.contrib.auth.models import User
from gestion_depot.models import ProfilUtilisateur
from gestion_depot.models.userActionLog import UserActionLog
from gestion_depot.forms import ProfilForm


@login_required
def profil_utilisateur(request):
    profil, _ = ProfilUtilisateur.objects.get_or_create(user=request.user)
    return render(request, 'gestion_depot/profil.html', {'profil': profil})


@login_required
def modifier_profil(request):
    profil, _ = ProfilUtilisateur.objects.get_or_create(user=request.user)

    if request.method == 'POST':
        form = ProfilForm(request.POST, request.FILES, instance=profil)
        if form.is_valid():
            form.save()
            UserActionLog.log_action(
                request.user, 'modification_profil', module='profil',
                details="Mise à jour du profil", request=request,
            )
            messages.success(request, "Profil mis à jour avec succès !")
            return redirect('gestion_depot:profil_utilisateur')
    else:
        form = ProfilForm(instance=profil)

    return render(request, 'gestion_depot/modifier_profil.html', {
        'form': form,
        'profil': profil,
    })
