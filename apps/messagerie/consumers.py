# apps/messagerie/consumers.py
import json
from channels.generic.websocket import AsyncWebsocketConsumer
from channels.db import database_sync_to_async
from django.contrib.auth import get_user_model

Utilisateur = get_user_model()


class NotificationConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        """Quand le client Flutter se connecte au WebSocket"""
        self.user = self.scope['user']
        
        # Vérifier que l'utilisateur est authentifié
        if not self.user or self.user.is_anonymous:
            print(f"❌ WebSocket rejeté: utilisateur non authentifié")
            await self.close(code=4001)
            return
        
        # Groupe privé pour cet utilisateur: notif_USERID
        self.room_group_name = f'notifications_{self.user.id}'
        
        # Ajouter l'utilisateur à son groupe
        await self.channel_layer.group_add(
            self.room_group_name,
            self.channel_name
        )
        
        # Accepter la connexion WebSocket
        await self.accept()
        
        # Sauvegarder l'email pour le disconnect
        self.user_email = self.user.email
        self.user_id = self.user.id
        
        print(f"✅ WebSocket connecté pour {self.user.email} (ID: {self.user.id})")
    
    async def disconnect(self, close_code):
        """Quand le client se déconnecte"""
        if hasattr(self, 'room_group_name'):
            await self.channel_layer.group_discard(
                self.room_group_name,
                self.channel_name
            )
        
        # Vérifier si l'attribut existe avant d'y accéder
        if hasattr(self, 'user_email'):
            print(f"❌ WebSocket déconnecté pour {self.user_email}")
        else:
            print(f"❌ WebSocket déconnecté (utilisateur inconnu)")
    
    async def receive(self, text_data):
        """
        Reçoit un message du client Flutter
        """
        try:
            data = json.loads(text_data)
            message_type = data.get('type')
            
            if message_type == 'mark_read':
                message_id = data.get('message_id')
                await self.mark_message_as_read(message_id)
            
            elif message_type == 'ping':
                await self.send(text_data=json.dumps({'type': 'pong'}))
                
        except json.JSONDecodeError:
            pass
    
    async def send_notification(self, event):
        """
        Envoie une notification au client Flutter
        Cette méthode est appelée depuis le signal
        """
        await self.send(text_data=json.dumps({
            'type': 'new_message',
            'conversation_id': event['conversation_id'],
            'message': event['message_data']
        }))
    
    @database_sync_to_async
    def mark_message_as_read(self, message_id):
        """Marquer un message comme lu"""
        from .models import Message
        try:
            message = Message.objects.get(id=message_id)
            if message.expediteur != self.user and not message.est_lu:
                message.est_lu = True
                from django.utils import timezone
                message.date_lecture = timezone.now()
                message.save()
                return True
        except Message.DoesNotExist:
            pass
        return False