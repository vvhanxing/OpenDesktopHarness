from PIL import ImageFont, features
print('raqm', features.check('raqm'))
print('freetype', features.version('freetype2'))
for name in ['bahnschrift.ttf','corbell.ttf','calibril.ttf','pala.ttf','palai.ttf','constan.ttf','georgiai.ttf','segoeuil.ttf','Candaral.ttf','consola.ttf']:
    try:
        f = ImageFont.truetype('C:/Windows/Fonts/'+name, 48)
        print('OK', name, f.getbbox('MASS 0123'), getattr(f,'get_variation_axes',lambda:None)())
    except Exception as e:
        print('FAIL', name, e)
