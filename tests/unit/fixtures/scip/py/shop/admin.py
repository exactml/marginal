from shop.order import User


def rename_user(user: User):
    user.save()
