/* Sombreadores del motor. Todo es función del tiempo: el mismo instante da siempre el mismo fotograma. */

const HEAD = `#version 300 es
precision highp float;
in vec2 uv; out vec4 o;
uniform vec2 res; uniform float t;
float h1(float n){return fract(sin(n*127.1)*43758.5453);}
float h2(vec2 p){p=fract(p*vec2(123.34,456.21));p+=dot(p,p+45.32);return fract(p.x*p.y);}
float vn(vec2 p){vec2 i=floor(p),f=fract(p);f=f*f*(3.-2.*f);
  return mix(mix(h2(i),h2(i+vec2(1,0)),f.x),mix(h2(i+vec2(0,1)),h2(i+vec2(1,1)),f.x),f.y);}
float fbm(vec2 p){float a=.5,s=0.;for(int i=0;i<4;i++){s+=a*vn(p);p=p*2.03+17.1;a*=.5;}return s;}
/* Motas en tres distancias. Las del fondo desaparecen detrás de lo que está cerca. */
float motes(vec2 p,float near,vec2 cam){
  float m=0.;
  for(float k=0.;k<3.;k++){
    vec2 g=p*vec2(6.,10.7)*(1.+k*.75)*vec2(res.x/res.y*1.78,1.)+vec2(t*.10*(k+1.)+k*3.1,-t*(.12+.05*k)+k*7.)+cam*12.*(k+1.);
    vec2 id=floor(g),f=fract(g)-.5; float r=h2(id+k*17.);
    vec2 d=(vec2(h2(id+3.),h2(id+9.))-.5)*.62+.10*vec2(sin(t*.8+r*30.),cos(t*.63+r*50.));
    float size=mix(.020,.085,r*r)*(k>1.?1.5:1.);
    m+=smoothstep(size,size*.15,length(f-d))*step(.62,h2(id+31.))*(.45+.55*sin(t*(.9+r)+r*40.))*step(near,.30+.32*k)*(1.-.22*k);
  }
  return max(0.,m);
}`;

export const VERTEX = `#version 300 es
in vec2 p; out vec2 uv;
void main(){uv=vec2(p.x*.5+.5,.5-p.y*.5);gl_Position=vec4(p,0,1);}`;

/* Foto a pantalla completa con cámara 3D: se marcha por el mapa de profundidad para que lo cercano tape lo lejano. */
export const PHOTO = HEAD + `
uniform sampler2D img,dep,ttl;
uniform vec2 isz,cam,foc,behind; uniform vec4 box;
uniform float zoom,dolly,roll,pivot,steps,focal,dof,dust,fog,leak,soft,light,aged,seed;
uniform vec3 warm;
void main(){
  float ra=res.x/res.y, ia=isz.x/isz.y;
  vec2 s=ra>ia?vec2(1.,ia/ra):vec2(ra/ia,1.);
  vec2 v=uv-.5; float cr=cos(roll),sr=sin(roll);
  v=vec2(cr*v.x*ra-sr*v.y,sr*v.x*ra+cr*v.y); v.x/=ra;
  v+=aged*.0016*vec2(h1(floor(t*12.))-.5,h1(floor(t*12.)+9.)-.5);
  vec2 c=v*s/zoom+foc;
  float hit=0.; vec3 col;
  if(soft>0.){
    col=vec3(0.); float w=0.;
    for(float i=0.;i<14.;i++){float a=i*2.39996,r=sqrt((i+.5)/14.);
      col+=textureLod(img,c+vec2(cos(a),sin(a))*r*.055*soft*s,2.+3.2*soft).rgb; w+=1.;}
    col/=w;
  }else{
    vec2 S=cam*s+(foc-c)*dolly, q=c-S*pivot;
    for(float i=0.;i<=steps;i++){
      float z=1.-i/steps;
      if(texture(dep,c+S*(z-pivot)).r>=z){
        float a=z,b=min(1.,z+1./steps);
        for(int k=0;k<4;k++){float m=(a+b)*.5; if(texture(dep,c+S*(m-pivot)).r>=m)a=m;else b=m;}
        q=c+S*(a-pivot); hit=a; break;
      }
    }
    float des=abs(hit-focal)*dof;
    if(des>.25){
      float l=min(3.4,des); col=vec3(0.);
      for(float i=0.;i<6.;i++){float a=i*1.0472+.4; col+=textureLod(img,q+vec2(cos(a),sin(a))*l*.0021*s,l*.62).rgb;}
      col=mix(texture(img,q).rgb,col/6.,smoothstep(.25,.7,des));
    }else col=texture(img,q).rgb;
  }
  if(fog>0.){
    vec3 mean=textureLod(img,vec2(.5,.25),7.).rgb;
    float n=fbm(vec2(uv.x*2.3*ra*1.78+t*.055,uv.y*3.4-t*.012)+cam*2.6+seed);
    n=smoothstep(.30,.82,n+.18*fbm(uv*6.+vec2(-t*.05,t*.02)));
    col=mix(col,mean*.55+vec3(.44,.46,.48),n*fog*smoothstep(.42,.04,hit));
  }
  if(behind.y>0.){
    vec2 slide=-(cam*s+(foc-c)*dolly)*(behind.x-pivot)*zoom/s;
    vec2 q=(uv-slide-box.xy)/box.zw;
    if(q.x>0.&&q.y>0.&&q.x<1.&&q.y<1.){
      vec4 x=texture(ttl,q); float a=behind.y*smoothstep(behind.x+.025,behind.x-.035,hit);
      col=mix(col,x.rgb/max(x.a,.001),x.a*a);
    }
  }
  col*=light;
  if(aged>0.){
    col*=1.+aged*(h1(floor(t*14.))-.5)*.07;
    float x=h1(floor(t*5.)+seed); col+=aged*.10*smoothstep(.0009,.0,abs(uv.x-x))*step(.55,h1(floor(t*5.)+4.));
  }
  if(leak>0.){
    vec2 g=vec2(.5+.62*sin(t*.31+seed),.16+.24*cos(t*.23+seed*2.));
    col+=warm*leak*pow(max(0.,1.-length((uv-g)*vec2(.95,.62))),2.6);
  }
  if(dust>0.) col+=mix(vec3(1.),warm*1.5,.6)*motes(uv,hit,cam)*dust;
  o=vec4(col,1);
}`;

/* Copia fotográfica flotando en 3D sobre su propia imagen desenfocada: para archivo apaisado o de poca resolución. */
export const PRINT = HEAD + `
uniform sampler2D img,dep;
uniform vec2 isz,cam,foc,size,pos; uniform vec3 turn,warm;
uniform float zoom,dust,sheen,light,aged,rim,pivot,seed,leak,crop;
mat3 rot(vec3 a){float cx=cos(a.x),sx=sin(a.x),cy=cos(a.y),sy=sin(a.y),cz=cos(a.z),sz=sin(a.z);
  return mat3(cy,0,-sy,0,1,0,sy,0,cy)*mat3(1,0,0,0,cx,sx,0,-sx,cx)*mat3(cz,sz,0,-sz,cz,0,0,0,1);}
vec3 plane(vec2 p,mat3 R){vec3 org=vec3(0,0,-2.4),dir=normalize(vec3(p,2.4)),n=R*vec3(0,0,1),c=vec3(pos,0);
  float k=dot(n,c-org)/dot(n,dir); return transpose(R)*(org+dir*k-c);}
float sdBox(vec2 p,vec2 b){vec2 d=abs(p)-b;return length(max(d,0.))+min(max(d.x,d.y),0.);}
void main(){
  float ra=res.x/res.y, ia=isz.x/isz.y; vec2 p=(uv-.5)*vec2(ra,1.);
  vec2 s=ra>ia?vec2(1.,ia/ra):vec2(ra/ia,1.);
  vec3 f=vec3(0.); vec2 c=(uv-.5)*s*.80+mix(vec2(.5),foc,.5)-cam*.55;
  for(float i=0.;i<14.;i++){float a=i*2.39996,r=sqrt((i+.5)/14.); f+=textureLod(img,c+vec2(cos(a),sin(a))*r*.06*s,5.2).rgb;}
  f/=14.; f=mix(vec3(dot(f,vec3(.3,.59,.11))),f,1.2); f=(f*.62+.38*pow(f,vec3(.6))*.55)*light+.025;
  f*=1.-.5*smoothstep(.2,.95,length((uv-.5)*vec2(.8,1.1)));
  mat3 R=rot(turn); vec3 l=plane(p,R), lb=plane(p-vec2(.016,.034),R);
  float sd=sdBox(lb.xy,size); f*=1.-.68*exp(-max(sd,0.)*11.);
  float d=sdBox(l.xy,size), e=max(fwidth(d),.0006);
  float inside=smoothstep(e,-e,d);
  vec2 inner=size-rim; vec2 q=l.xy/(2.*inner)*vec2(crop,1.);
  vec3 paper=vec3(.945,.93,.895)*(.965+.05*vn(l.xy*260.));
  vec2 k=q/zoom+foc;
  vec2 S=cam*.55; float hit=0.; vec2 w=k-S*pivot;
  for(float i=0.;i<=14.;i++){float z=1.-i/14.; vec2 r=k+S*(z-pivot); if(texture(dep,r).r>=z){hit=z;w=r;break;}}
  vec3 photo=texture(img,w).rgb;
  photo*=1.+aged*(h1(floor(t*14.))-.5)*.05;
  float edge=sdBox(l.xy,inner), ee=max(fwidth(edge),.0006);
  vec3 copy=mix(paper,photo,smoothstep(ee,-ee,edge));
  copy*=.90+.16*dot(normalize(R*vec3(0,0,-1)),normalize(vec3(-.4,-.5,-1.)));
  copy+=vec3(1.,.96,.88)*.20*exp(-pow((l.x*.8+l.y*.45-sheen)/.13,2.));
  vec3 col=mix(f,copy*light,inside);
  if(leak>0.) col+=warm*leak*pow(max(0.,1.-length((uv-vec2(.5+.6*sin(t*.27+seed),.1))*vec2(.95,.6))),2.6);
  if(dust>0.) col+=mix(vec3(1.),warm*1.5,.6)*motes(uv,inside*.32,cam)*dust;
  o=vec4(col,1);
}`;

/* Vuelo sobre imágenes de satélite: una lámina por nivel de zoom, todas centradas en el destino. */
export const MAP = HEAD + `
uniform highp sampler2DArray tiles;
uniform vec2 msz,pan; uniform float Z,L0,L1,clouds,light,marine;
vec3 level(float L,vec2 px){vec2 q=px*exp2(L-Z)/msz+.5;
  vec3 c=texture(tiles,vec3(clamp(q,.002,.998),L-L0)).rgb;
  return L<marine+.5?pow(c*1.22,vec3(.80)):pow(c,vec3(.94))*1.12;}
void main(){
  vec2 px=(uv-.5)*res*(1080./min(res.x,res.y))+pan;
  float x=clamp(Z-.1,L0,L1), a=floor(x), w=smoothstep(0.,.42,fract(x));
  vec3 col=mix(level(max(L0,a-1.),px),level(a,px),x>=L1?1.:w);
  // Mar abierto, siempre del mismo azul: cada pasada del satélite lo trae de un color y dejaba parches.
  float sea=smoothstep(.05,.20,col.b-max(col.r,col.g*.96)); col=mix(col,vec3(.030,.085,.170),sea*.92);
  float g=dot(col,vec3(.3,.59,.11)); col=mix(vec3(g),col,.84);
  col=col*col*(3.-2.*col)*.55+col*.5;
  if(clouds>0.){
    vec2 w2=px*exp2(clamp(6.6-Z,-3.,.7))*.0062+vec2(t*.05,t*.02);
    float n=smoothstep(.50,.86,fbm(w2)+.25*fbm(w2*3.1+4.));
    float shade=smoothstep(.50,.86,fbm(w2+vec2(.09,.13)));
    col*=1.-.45*shade*clouds; col=mix(col,vec3(.93,.95,.98),n*clouds);
  }
  float v=length((uv-.5)*vec2(1.05,.92)); col*=1.-.55*smoothstep(.28,.78,v);
  o=vec4(col*light,1);
}`;

/* Mezcla de planos (transiciones), color, halo de luces altas, aberración, viñeta y grano. */
export const POST = HEAD + `
uniform sampler2D A,B;
uniform float p,kind,contrast,satur,bloom,vignette,grain,jolt,flash,black,veilTop,veilBottom,veilRise;
uniform vec2 dir; uniform vec3 warm,shadow,highlight;
vec3 a_(vec2 q){return texture(A,vec2(q.x,1.-q.y)).rgb;}
vec3 b_(vec2 q){return texture(B,vec2(q.x,1.-q.y)).rgb;}
float smoother(float x){return x*x*x*(x*(6.*x-15.)+10.);}
vec3 scene(vec2 q){
  if(kind<.5) return a_(q);
  if(kind<1.5){ // barrido de cámara
    float e=smoother(p), v=sin(p*3.14159)*.22; vec3 c=vec3(0.);
    for(float i=0.;i<14.;i++){vec2 r=q+dir*(e+(i/13.-.5)*v); vec2 g=abs(dir);
      float k=dot(r,g)*sign(dir.x+dir.y); bool sig=dir.x+dir.y>0.?dot(r,g)>1.:dot(r,g)<0.;
      vec2 m=1.-abs(1.-mod(sig?r-dir:r,2.)); c+=sig?b_(m):a_(m);}
    return c/14.;
  }
  if(kind<2.5){ // atravesar la imagen
    float e=smoother(p); vec3 c=vec3(0.); float w=0.; bool sig=p>.5;
    float z=sig?mix(.62,1.,1.-pow(1.-(p-.5)*2.,3.)):mix(1.,1.9,pow(p*2.,2.6));
    float r=.34*sin(p*3.14159);
    for(float i=0.;i<14.;i++){float k=1.-r*(i/13.)*.55; vec2 m=(q-.5)*k/z+.5; m=1.-abs(1.-mod(m,2.)); float f=1.-i/20.; c+=(sig?b_(m):a_(m))*f; w+=f;}
    return c/w;
  }
  if(kind<3.5){ // fuga de luz
    float n=fbm(q*vec2(1.6,2.4)+dir*p*1.3+3.); vec3 c=mix(a_(q),b_(q),smoothstep(.36,.64,p+(n-.5)*.35));
    float k=sin(p*3.14159); vec2 g=q-vec2(mix(-.25,1.25,p),.35+.3*n);
    return c+vec3(1.,.46,.17)*pow(k,1.7)*(.05+.80*pow(max(0.,1.-length(g*vec2(.9,.55))),2.2));
  }
  if(kind<4.5){ // disolvencia por zonas, como tinta que cala en el papel
    float n=fbm(q*vec2(1.1,1.7)+7.)*.8+.2*dot(b_(q),vec3(.3,.59,.11)); float e=mix(-.28,1.18,smoother(p));
    float m=smoothstep(e+.24,e-.24,n);
    return mix(a_(.5+(q-.5)*(1.-.05*p)),b_(.5+(q-.5)*(.94+.06*p)),m)+vec3(1.,.52,.2)*.22*m*(1.-m);
  }
  // fundido lento a negro
  return p<.5?a_(q)*(1.-smoother(p*2.)):b_(q)*smoother(p*2.-1.);
}
void main(){
  vec2 q=uv, d=uv-.5; q=.5+d*(1.-.022*jolt);
  q+=jolt*.008*vec2(sin(t*71.),cos(t*83.));
  vec3 col=scene(q);
  float ab=.0016+.010*jolt;
  if(kind<.5&&jolt>.02){col.r=scene(q+d*ab).r; col.b=scene(q-d*ab).b;}
  if(bloom>0.){vec2 y=vec2(q.x,1.-q.y); vec3 h=textureLod(A,y,4.3).rgb*.5+textureLod(A,y,5.6).rgb*.5; if(kind>.5)h=mix(h,textureLod(B,y,5.).rgb,p);
    col+=max(vec3(0.),h-.46)*vec3(1.,.90,.76)*bloom;}
  vec3 over=max(col-.80,0.); col=min(col,.80)+.20*(1.-exp(-over/.20)); // las luces altas se comprimen, no se invierten
  float g=dot(col,vec3(.2126,.7152,.0722)); col=max(vec3(0.),mix(vec3(g),col,satur));
  col=mix(col,col*col*(3.-2.*col),contrast);
  g=dot(col,vec3(.2126,.7152,.0722)); col+=shadow*pow(max(0.,1.-g),3.)+highlight*g*g;
  col*=1.-vignette*smoothstep(.34,.92,length(d*vec2(.92,1.06)));
  col*=1.-veilTop*smoothstep(.40,.0,uv.y); col*=1.-veilBottom*smoothstep(veilRise,veilRise+.28,uv.y);
  col=mix(col,vec3(1.,.95,.86),flash); col*=1.-black;
  float n=h2(gl_FragCoord.xy*(1080./min(res.x,res.y))+fract(t)*vec2(311.,173.))+h2(gl_FragCoord.yx+fract(t*1.7)*97.)-1.;
  col+=n*grain*(1.1-g*.6);
  o=vec4(col,1);
}`;
