from rest_framework import viewsets, permissions, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied
from django.http import HttpResponse
from .models import Paiement, Recu
from .serializers import PaiementSerializer, PaiementCreateSerializer, RecuSerializer
from notifications.models import Notification
from notifications.fcm_service import notify_user
from django.utils import timezone
from locataires.models import Locataire
from django.conf import settings
import os
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from django.http import HttpResponse
from io import BytesIO
from reportlab.lib import colors


class PaiementViewSet(viewsets.ModelViewSet):
    queryset = Paiement.objects.all()
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        if user.role == 'locataire':
            return Paiement.objects.filter(locataire=user)
        elif user.role == 'proprietaire':
            return Paiement.objects.filter(proprietaire=user)
        return Paiement.objects.none()

    def get_serializer_class(self):
        if self.action == 'create':
            return PaiementCreateSerializer
        return PaiementSerializer

    def perform_create(self, serializer):
        paiement = serializer.save()
        unite = paiement.unite
        
        # ⭐ SI PAIEMENT EN LIGNE (MTN/MOOV/CELTIS) - VALIDER IMMÉDIATEMENT ⭐
        if paiement.mode_paiement != 'especes':
            # Valider le paiement
            paiement.statut = 'valide'
            paiement.save()
            
            # ⭐ OCCUPER L'UNITÉ APRÈS PAIEMENT VALIDÉ ⭐
            unite.statut = 'occupe'
            unite.locataire_actuel = paiement.locataire
            unite.date_debut_location = timezone.now()
            unite.save()
            
            # ⭐ AJOUTER LE LOCATAIRE À LA PROPRIÉTÉ ⭐
            Locataire.objects.get_or_create(
                utilisateur=paiement.locataire,
                propriete=unite.propriete,
                defaults={
                    'unite': unite,
                    'date_entree': timezone.now().date(),
                    'mode_paiement': 'en_ligne',
                    'est_actif': True
                }
            )
            
            # Générer le reçu
            paiement.confirmer()
            
            # Notification push au propriétaire
            notify_user(
                unite.proprietaire,
                'Paiement reçu',
                f"{paiement.locataire.get_full_name()} a effectué un paiement de {paiement.montant} FCFA pour {unite.nom}.",
                {'type': 'paiement', 'paiement_id': str(paiement.id)}
            )
            
            # Notification push au locataire
            notify_user(
                paiement.locataire,
                'Paiement confirmé',
                f"Votre paiement du loyer de {paiement.montant} FCFA pour l'unité {unite.nom} a été effectué avec succès.",
                {'type': 'paiement', 'paiement_id': str(paiement.id)}
            )
        
        # ⭐ SI PAIEMENT EN ESPÈCES - GARDER EN ATTENTE ⭐
        else:
            # Notification au propriétaire qu'un paiement en espèces est en attente
            Notification.objects.create(
                destinataire=unite.proprietaire,
                type='paiement',
                titre='Paiement en espèces en attente',
                message=f"{paiement.locataire.get_full_name()} a déclaré un paiement de {paiement.montant} FCFA en espèces pour {unite.nom}. Veuillez valider.",
                lien=f'/paiements/{paiement.id}'
            )
            
            # Notification push au propriétaire
            notify_user(
                unite.proprietaire,
                'Paiement en espèces en attente',
                f"{paiement.locataire.get_full_name()} a déclaré un paiement de {paiement.montant} FCFA. À valider.",
                {'type': 'paiement', 'paiement_id': str(paiement.id)}
            )

    # ⭐ ENDPOINTS POUR PAIEMENTS EN ESPÈCES ⭐
    
    @action(detail=False, methods=['get'])
    def en_attente(self, request):
        """Récupère les paiements en espèces en attente (pour propriétaire)"""
        if request.user.role != 'proprietaire':
            return Response(
                {'error': 'Accès réservé aux propriétaires'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        paiements = Paiement.objects.filter(
            mode_paiement='especes',
            statut='en_attente',
            proprietaire=request.user
        )
        serializer = self.get_serializer(paiements, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def accepter(self, request, pk=None):
        """Accepte un paiement en espèces"""
        paiement = self.get_object()
        
        # Vérifier que l'utilisateur est le propriétaire
        if request.user.role != 'proprietaire' or paiement.proprietaire != request.user:
            return Response(
                {'error': 'Vous n\'êtes pas autorisé'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        # Vérifier que le paiement est en attente
        if paiement.statut != 'en_attente':
            return Response(
                {'error': 'Ce paiement n\'est plus en attente'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # Vérifier que c'est un paiement en espèces
        if paiement.mode_paiement != 'especes':
            return Response(
                {'error': 'Cette action n\'est disponible que pour les paiements en espèces'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # Valider le paiement
        paiement.statut = 'valide'
        paiement.save()
        
        # ⭐ OCCUPER L'UNITÉ APRÈS VALIDATION DU PAIEMENT ESPÈCES ⭐
        unite = paiement.unite
        unite.statut = 'occupe'
        unite.locataire_actuel = paiement.locataire
        unite.date_debut_location = timezone.now()
        unite.save()
        
        # ⭐ AJOUTER LE LOCATAIRE À LA PROPRIÉTÉ - VÉRIFIER LA CRÉATION ⭐
        locataire_obj, created = Locataire.objects.get_or_create(
            utilisateur=paiement.locataire,
            propriete=unite.propriete,
            defaults={
                'unite': unite,
                'date_entree': timezone.now().date(),
                'mode_paiement': 'especes',
                'est_actif': True
            }
        )
        
        # ⭐ LOG POUR DÉBOGUER ⭐
        print(f"🔍 Locataire créé: {created}")
        print(f"🔍 Locataire ID: {locataire_obj.id}")
        print(f"🔍 Propriété: {unite.propriete.nom}")
        print(f"🔍 Montant: {paiement.montant} FCFA")
        
        # Générer le reçu
        paiement.confirmer()
        
        # Créer une notification dans la base de données
        Notification.objects.create(
            destinataire=paiement.locataire,
            type='paiement',
            titre='Paiement accepté',
            message=f"Votre paiement de {paiement.montant} FCFA a été accepté. L'unité {unite.nom} est maintenant à vous.",
            lien=f'/paiements/{paiement.id}'
        )
        
        # Envoyer notification push au locataire
        notify_user(
            paiement.locataire,
            'Paiement accepté',
            f'Votre paiement de {paiement.montant} FCFA a été accepté. L\'unité {unite.nom} est maintenant à vous.',
            {'type': 'paiement', 'paiement_id': str(paiement.id)}
        )
        
        # ⭐ RÉPONSE AVEC LE MONTANT ⭐
        return Response({
            'message': 'Paiement accepté avec succès',
            'statut': paiement.statut,
            'unite_statut': unite.statut,
            'montant': str(paiement.montant),
            'montant_int': int(paiement.montant),
            'locataire_cree': created,
            'locataire': {
                'id': locataire_obj.id,
                'nom': paiement.locataire.last_name,
                'prenom': paiement.locataire.first_name,
                'email': paiement.locataire.email,
                'telephone': paiement.locataire.telephone,
                'propriete_id': unite.propriete.id,
                'propriete_nom': unite.propriete.nom,
                'unite_id': unite.id,
                'unite_nom': unite.nom,
                'montant': str(paiement.montant),
                'date_entree': timezone.now().date().isoformat(),
                'est_actif': True
            }
        })

    @action(detail=True, methods=['post'])
    def refuser(self, request, pk=None):
        """Refuse un paiement en espèces"""
        paiement = self.get_object()
        
        # Vérifier que l'utilisateur est le propriétaire
        if request.user.role != 'proprietaire' or paiement.proprietaire != request.user:
            return Response(
                {'error': 'Vous n\'êtes pas autorisé'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        # Vérifier que le paiement est en attente
        if paiement.statut != 'en_attente':
            return Response(
                {'error': 'Ce paiement n\'est plus en attente'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # Vérifier que c'est un paiement en espèces
        if paiement.mode_paiement != 'especes':
            return Response(
                {'error': 'Cette action n\'est disponible que pour les paiements en espèces'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # Refuser le paiement
        paiement.statut = 'refuse'
        paiement.save()
        
        # Créer une notification dans la base de données
        Notification.objects.create(
            destinataire=paiement.locataire,
            type='paiement',
            titre='Paiement refusé',
            message=f"Votre paiement de {paiement.montant} FCFA a été refusé. Veuillez contacter le propriétaire.",
            lien=f'/paiements/{paiement.id}'
        )
        
        # Envoyer notification push au locataire
        notify_user(
            paiement.locataire,
            'Paiement refusé',
            f'Votre paiement de {paiement.montant} FCFA a été refusé',
            {'type': 'paiement', 'paiement_id': str(paiement.id)}
        )
        
        return Response({
            'message': 'Paiement refusé',
            'statut': paiement.statut
        })

    @action(detail=True, methods=['get'])
    def recu(self, request, pk=None):
        paiement = self.get_object()
        try:
            recu = paiement.recu
            recu.nombre_telechargements += 1
            recu.save()
            serializer = RecuSerializer(recu)
            return Response(serializer.data)
        except Recu.DoesNotExist:
            return Response({'error': 'Reçu non trouvé'}, status=status.HTTP_404_NOT_FOUND)


class RecuViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Recu.objects.all()
    serializer_class = RecuSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        if user.role == 'locataire':
            return Recu.objects.filter(paiement__locataire=user)
        elif user.role == 'proprietaire':
            return Recu.objects.filter(paiement__proprietaire=user)
        return Recu.objects.none()

    @action(detail=True, methods=['get', 'post'])
    def telecharger(self, request, pk=None):
        """Télécharge un reçu professionnel au format PDF (style facture)"""
        recu = self.get_object()
        paiement = recu.paiement

        # Vérification des droits
        user = request.user
        if user.role == 'locataire' and paiement.locataire != user:
            raise PermissionDenied("Vous n'êtes pas autorisé à télécharger ce reçu.")
        elif user.role == 'proprietaire' and paiement.proprietaire != user:
            raise PermissionDenied("Vous n'êtes pas autorisé à télécharger ce reçu.")

        recu.nombre_telechargements += 1
        recu.save()

        try:
            buffer = BytesIO()
            # Document avec marges réduites pour occuper tout l'espace
            doc = SimpleDocTemplate(
                buffer,
                pagesize=A4,
                topMargin=10*mm,
                bottomMargin=10*mm,
                leftMargin=15*mm,
                rightMargin=15*mm,
            )
            story = []

            # ----- Styles personnalisés -----
            styles = getSampleStyleSheet()
            bleu_fonce = colors.HexColor('#1A4D8C')
            bleu_clair = colors.HexColor('#E6F0FA')
            gris_fonce = colors.HexColor('#333333')
            gris_clair = colors.HexColor('#F5F5F5')
            blanc = colors.white

            # Titre principal
            titre_style = ParagraphStyle(
                name='TitrePrincipal',
                parent=styles['Title'],
                fontName='Helvetica-Bold',
                fontSize=28,
                textColor=bleu_fonce,
                alignment=TA_CENTER,
                spaceAfter=6,
            )
            sous_titre_style = ParagraphStyle(
                name='SousTitre',
                parent=styles['Normal'],
                fontName='Helvetica',
                fontSize=14,
                textColor=gris_fonce,
                alignment=TA_CENTER,
                spaceAfter=20,
            )

            # Styles pour les sections (en‑tête coloré)
            section_style = ParagraphStyle(
                name='Section',
                parent=styles['Normal'],
                fontName='Helvetica-Bold',
                fontSize=14,
                textColor=blanc,
                backColor=bleu_fonce,
                spaceAfter=6,
                spaceBefore=12,
                leftIndent=5,
                rightIndent=5,
            )

            # Style pour le texte normal
            texte_style = ParagraphStyle(
                name='Texte',
                parent=styles['Normal'],
                fontName='Helvetica',
                fontSize=11,
                textColor=gris_fonce,
                leading=14,
            )

            # Style pour les labels (gras)
            label_style = ParagraphStyle(
                name='Label',
                parent=texte_style,
                fontName='Helvetica-Bold',
                textColor=bleu_fonce,
            )

            # ----- Logo (optionnel) -----
            logo_path = os.path.join(settings.BASE_DIR, 'static', 'images', 'Logo.jpg')
            if os.path.exists(logo_path):
                story.append(Image(logo_path, width=55*mm, height=22*mm, hAlign='CENTER'))
                story.append(Spacer(1, 5*mm))

            story.append(Paragraph("LOYASMART", titre_style))
            story.append(Paragraph("Reçu de paiement", sous_titre_style))

            # ---- Informations générales (numéro, date) avec fond gris clair ----
            info_data = [
                [Paragraph("N° reçu :", label_style), Paragraph(recu.numero_recu, texte_style),
                Paragraph("Date :", label_style), Paragraph(recu.date_generation.strftime('%d/%m/%Y %H:%M'), texte_style)]
            ]
            info_table = Table(info_data, colWidths=[doc.width*0.2, doc.width*0.3, doc.width*0.2, doc.width*0.3])
            info_table.setStyle(TableStyle([
                ('BACKGROUND', (0,0), (-1,0), gris_clair),
                ('GRID', (0,0), (-1,0), 0.5, bleu_fonce),
                ('ALIGN', (0,0), (0,0), 'RIGHT'),
                ('ALIGN', (2,0), (2,0), 'RIGHT'),
                ('VALIGN', (0,0), (-1,0), 'MIDDLE'),
                ('PADDING', (0,0), (-1,0), 8),
            ]))
            story.append(info_table)
            story.append(Spacer(1, 8*mm))

            # ----- Fonction pour créer une section structurée (table à 2 colonnes) -----
            def ajouter_section(titre, champs):
                # Titre de section avec fond bleu
                story.append(Paragraph(titre, section_style))
                data = []
                for label, valeur in champs:
                    data.append([Paragraph(label, label_style), Paragraph(valeur, texte_style)])
                if data:
                    t = Table(data, colWidths=[doc.width*0.3, doc.width*0.7])
                    t.setStyle(TableStyle([
                        ('BACKGROUND', (0,0), (0,-1), gris_clair),
                        ('GRID', (0,0), (-1,-1), 0.2, bleu_fonce),
                        ('VALIGN', (0,0), (-1,-1), 'TOP'),
                        ('PADDING', (0,0), (-1,-1), 6),
                    ]))
                    story.append(t)
                    story.append(Spacer(1, 6*mm))

            # ---- Propriétaire ----
            proprio_champs = [
                ("Nom :", paiement.proprietaire.get_full_name()),
                ("Email :", paiement.proprietaire.email),
                ("Téléphone :", paiement.proprietaire.telephone or "Non renseigné"),
            ]
            ajouter_section("PROPRIÉTAIRE", proprio_champs)

            # ---- Locataire ----
            locataire_champs = [
                ("Nom :", paiement.locataire.get_full_name()),
                ("Email :", paiement.locataire.email),
                ("Téléphone :", paiement.locataire.telephone or "Non renseigné"),
            ]
            ajouter_section("LOCATAIRE", locataire_champs)

            # ---- Unité ----
            unite_champs = [
                ("Nom :", paiement.unite.nom),
                ("Adresse :", f"{paiement.unite.adresse}, {paiement.unite.ville}"),
            ]
            ajouter_section("UNITÉ", unite_champs)

            # ---- Détails du paiement ----
            paiement_champs = [
                ("Type :", paiement.get_type_paiement_display()),
                ("Montant :", f"{paiement.montant} FCFA"),
                ("Mode :", paiement.get_mode_paiement_display()),
                ("Période :", f"du {paiement.periode_debut} au {paiement.periode_fin}"),
                ("Numéro de transaction :", paiement.numero_paiement),
            ]
            ajouter_section("DÉTAILS DU PAIEMENT", paiement_champs)

            # ---- Pied de page (remerciements) ----
            story.append(Spacer(1, 15*mm))
            pied_style = ParagraphStyle(
                name='Pied',
                parent=texte_style,
                fontSize=9,
                textColor=gris_fonce,
                alignment=TA_CENTER,
            )
            story.append(Paragraph("Merci de votre confiance. Ce reçu est généré automatiquement.", pied_style))
            story.append(Paragraph("LoyaSmart - Gestion locative intelligente", pied_style))

            doc.build(story)
            buffer.seek(0)

            response = HttpResponse(buffer.getvalue(), content_type='application/pdf')
            response['Content-Disposition'] = f'inline; filename="recu_{recu.id}.pdf"'
            response['Content-Length'] = buffer.getbuffer().nbytes
            return response

        except Exception as e:
            print(f"❌ Erreur génération PDF: {e}")
            return Response(
                {'error': f'Erreur lors de la génération du PDF: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
    @action(detail=True, methods=['get'], url_path='download')
    def download_pdf(self, request, pk=None):
        """Télécharge directement le PDF (alias pour compatibilité)"""
        return self.telecharger(request, pk)